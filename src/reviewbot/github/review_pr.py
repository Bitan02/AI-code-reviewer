"""Review one pull request end to end: the "post" stage around the review pipeline.

    fetch PR -> skip? (closed, draft, already reviewed) -> fetch diff (+ source context)
    -> run_review (plan, guard, understand, specialists, aggregate) -> post one review

Shared by the GitHub App server and the GitHub Action, so both behave identically.

Idempotency: the marker check runs twice, before the (slow, paid) review and again right
before posting, because a redelivered webhook may have reviewed the same commit meanwhile.
A review is posted with event=COMMENT: the bot can't approve or block anything.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from reviewbot import log
from reviewbot.config import ReviewConfig, Settings
from reviewbot.diff.parse import parse_diff
from reviewbot.github.client import DiffTooLargeError, GitHubClient, GitHubError, PullRequest
from reviewbot.github.format import inline_comments, summary_body
from reviewbot.github.webhook import already_reviewed
from reviewbot.llm.budget import (
    BudgetExceededError,
    BudgetTracker,
    PricingError,
    append_ledger,
    load_price,
    run_cap_usd,
)
from reviewbot.llm.client import LLMClient
from reviewbot.llm.factory import ConfigError, make_client, make_pacer
from reviewbot.llm.pacing import Pacer
from reviewbot.models import ReviewResult
from reviewbot.pipeline.runner import Deps, run_review

MAX_CONTEXT_FILES = 30  # fetch full files for extra context lines, up to this many

Status = Literal["posted", "skipped", "refused", "failed"]


@dataclass
class Outcome:
    status: Status
    detail: str
    result: ReviewResult | None = None
    review_url: str | None = None


def diff_from_files(files: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Rebuild a unified diff from the per-file patches of the "list files" API.

    Used when GitHub refuses to render the whole diff (too large). Files GitHub sends no
    patch for (binary or individually too large) are returned separately so they are
    reported as *not reviewed* instead of silently disappearing.
    """
    parts: list[str] = []
    missing: list[str] = []
    for f in files:
        new = f["filename"]
        old = f.get("previous_filename") or new
        status = f.get("status", "modified")
        patch = f.get("patch")
        if patch is None:
            if status != "removed":
                missing.append(new)
            continue
        head = [f"diff --git a/{old} b/{new}"]
        if status == "added":
            head += ["new file mode 100644", "--- /dev/null", f"+++ b/{new}"]
        elif status == "removed":
            head += ["deleted file mode 100644", f"--- a/{old}", "+++ /dev/null"]
        else:
            if old != new:
                head += [f"rename from {old}", f"rename to {new}"]
            head += [f"--- a/{old}", f"+++ b/{new}"]
        parts.append("\n".join(head) + "\n" + patch.rstrip("\n") + "\n")
    return "".join(parts), missing


async def fetch_sources(gh: GitHubClient, pr: PullRequest, diff_text: str
                        ) -> dict[str, list[str]]:
    """Full new-version files, so the chunker can add context lines around each hunk."""
    paths = [f.path for f in parse_diff(diff_text)
             if f.new_path and f.status != "deleted" and not f.is_binary][:MAX_CONTEXT_FILES]
    sem = asyncio.Semaphore(4)

    async def one(path: str) -> tuple[str, list[str] | None]:
        async with sem:
            try:
                return path, await gh.get_file_lines(pr, path)
            except GitHubError:
                return path, None  # context is a nice-to-have, never a reason to fail

    pairs = await asyncio.gather(*(one(p) for p in paths))
    return {p: lines for p, lines in pairs if lines is not None}


async def review_pull_request(
    gh: GitHubClient,
    owner: str,
    repo: str,
    number: int,
    *,
    settings: Settings,
    http: httpx.AsyncClient,
    config: ReviewConfig | None = None,
    llm: LLMClient | None = None,
    pacer: Pacer | None = None,
    review_drafts: bool = False,
    post: bool = True,
    on_result: Callable[[ReviewResult], None] | None = None,
) -> Outcome:
    where = f"{owner}/{repo}#{number}"
    try:
        client = llm or make_client(settings.reviewbot_reviewer_model, settings, http)
    except ConfigError as e:
        # e.g. no API key: refuse up front and post nothing (a review that reviewed
        # nothing would only be noise).
        log.log("review_refused", pr=where, reason=str(e))
        return Outcome("refused", str(e))
    pr = await gh.get_pull(owner, repo, number)
    if pr.state != "open":
        return Outcome("skipped", f"{where} is {pr.state}")
    if pr.draft and not review_drafts:
        return Outcome("skipped", f"{where} is a draft")
    if already_reviewed(pr.head_sha, await gh.review_bodies(pr)):
        return Outcome("skipped", f"{where} @ {pr.head_sha[:7]} already reviewed")

    unreviewed: list[str] = []
    try:
        diff_text = await gh.get_diff(pr)
    except DiffTooLargeError:
        log.log("diff_too_large", pr=where, fallback="per-file patches")
        diff_text, unreviewed = diff_from_files(await gh.list_files(pr))
    sources = await fetch_sources(gh, pr, diff_text)

    spec = settings.reviewbot_reviewer_model
    provider = llm.provider if llm is not None else spec.partition(":")[0]
    model = llm.model if llm is not None else spec.partition(":")[2]
    try:
        price = load_price(settings.reviewbot_pricing_path, provider, model)
        cap = run_cap_usd(run_budget_inr=settings.reviewbot_run_budget_inr,
                          total_budget_inr=settings.reviewbot_total_budget_inr,
                          usd_inr=settings.reviewbot_usd_inr_rate,
                          ledger_path=settings.reviewbot_ledger_path)
    except (PricingError, BudgetExceededError) as e:
        log.log("review_refused", pr=where, reason=str(e))
        return Outcome("refused", str(e))

    budget = BudgetTracker(price, cap)
    deps = Deps(client=client, budget=budget, source=sources.get,
                usd_inr=settings.reviewbot_usd_inr_rate,
                pacer=pacer or make_pacer(provider, settings))
    try:
        result = await run_review(diff_text, deps, config=config, pr_title=pr.title,
                                  pr_body=pr.body)
    finally:
        append_ledger(settings.reviewbot_ledger_path, run_id=where, kind="github-review",
                      model=f"{provider}:{model}", usage=budget.usage)
    if on_result is not None:
        on_result(result)
    if not post:
        return Outcome("skipped", "post disabled (dry run)", result)

    # Second marker check: a redelivered event may have finished this commit meanwhile.
    if already_reviewed(pr.head_sha, await gh.review_bodies(pr)):
        return Outcome("skipped", f"{where} reviewed by another worker meanwhile", result)

    comments = inline_comments(result.findings)
    try:
        posted = await gh.create_review(
            pr, summary_body(result, head_sha=pr.head_sha, unreviewed_files=unreviewed),
            comments)
    except GitHubError as e:
        if e.status != 422 or not comments:
            raise
        # 422 = GitHub rejected a comment position (e.g. the PR moved on). Don't lose the
        # findings: post them all in the summary instead.
        log.log("inline_rejected", pr=where, error=str(e)[:300])
        posted = await gh.create_review(
            pr, summary_body(result, head_sha=pr.head_sha, inline_ok=False,
                             unreviewed_files=unreviewed), [])
    log.log("review_posted", pr=where, findings=len(result.findings),
            complete=result.coverage.complete and not unreviewed, cost_inr=result.cost_inr)
    return Outcome("posted", f"{len(result.findings)} finding(s)", result,
                   posted.get("html_url"))
