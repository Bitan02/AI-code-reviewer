"""Command line: review a diff file and write JSON findings.

    reviewbot review change.diff --out findings.json
    reviewbot review change.diff --dry-run        # plan + worst-case cost, no LLM calls
    reviewbot pr --repo owner/name --number 7     # review a GitHub PR and post the review
    reviewbot pr                                  # same, inside a GitHub Action (PR event)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

from reviewbot import log
from reviewbot.config import ReviewConfig, Settings
from reviewbot.diff.chunk import SourceProvider, plan_review
from reviewbot.diff.parse import parse_diff
from reviewbot.diff.render import estimate_tokens, render_unit
from reviewbot.llm.budget import (
    BudgetExceededError,
    BudgetTracker,
    PricingError,
    append_ledger,
    load_price,
    run_cap_usd,
)
from reviewbot.llm.factory import HTTP_TIMEOUT, ConfigError, make_client, make_pacer
from reviewbot.pipeline.runner import CATEGORIES, Deps, run_review


def _source_provider(root: Path | None) -> SourceProvider | None:
    if root is None:
        return None
    base = root.resolve()

    def read(path: str) -> list[str] | None:
        p = (base / path).resolve()
        # The path comes from the (untrusted) diff: never read outside the given folder.
        if not p.is_relative_to(base) or not p.is_file():
            return None
        try:
            return p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None

    return read


def _dry_run(diff_text: str, cfg: ReviewConfig, settings: Settings, spec: str,
             source: SourceProvider | None) -> int:
    provider, _, model = spec.partition(":")
    plan = plan_review(parse_diff(diff_text), unit_token_budget=cfg.unit_token_budget,
                       source=source, context_lines=cfg.context_lines)
    price = load_price(settings.reviewbot_pricing_path, provider, model)
    overhead = 900  # system prompt + summary, rough
    worst = price.cost(cfg.understand_token_budget + overhead, cfg.understand_max_output_tokens)
    for u in plan.units:
        worst += len(CATEGORIES) * price.cost(
            estimate_tokens(render_unit(u)) + overhead, cfg.specialist_max_output_tokens)
    print(f"files: {len(plan.files)}  units: {len(plan.units)}  "
          f"llm calls: {1 + len(plan.units) * len(CATEGORIES)}")
    for u in plan.units:
        print(f"  {u.id}: ~{u.est_tokens} tokens  {', '.join(u.files)}")
    for s in plan.skipped:
        print(f"  skipped {s.path}: {s.reason}")
    print(f"worst-case cost: ${worst:.4f} = ₹{worst * settings.reviewbot_usd_inr_rate:.2f} "
          f"(real cost is usually far lower: output rarely hits the limit)")
    return 0


async def _review(args: argparse.Namespace) -> int:
    settings = Settings()
    cfg = ReviewConfig(confidence_threshold=args.threshold, max_comments=args.max_comments,
                       max_concurrency=args.concurrency)
    diff_text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
    source = _source_provider(args.source_root)
    spec = args.model or settings.reviewbot_reviewer_model
    log.set_enabled(not args.quiet)

    if args.dry_run:
        return _dry_run(diff_text, cfg, settings, spec, source)

    provider, _, model = spec.partition(":")
    try:
        price = load_price(settings.reviewbot_pricing_path, provider, model)
        cap = run_cap_usd(
            run_budget_inr=args.budget_inr or settings.reviewbot_run_budget_inr,
            total_budget_inr=settings.reviewbot_total_budget_inr,
            usd_inr=settings.reviewbot_usd_inr_rate,
            ledger_path=settings.reviewbot_ledger_path,
        )
    except (PricingError, BudgetExceededError) as e:
        print(f"refusing to run: {e}", file=sys.stderr)
        return 2

    budget = BudgetTracker(price, cap)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
        try:
            client = make_client(spec, settings, http)
        except ConfigError as e:
            print(f"refusing to run: {e}", file=sys.stderr)
            return 2
        deps = Deps(client=client, budget=budget, source=source,
                    usd_inr=settings.reviewbot_usd_inr_rate,
                    pacer=make_pacer(provider, settings))
        try:
            result = await run_review(diff_text, deps, config=cfg, pr_title=args.title or "",
                                      pr_body=args.body or "")
        finally:
            # Record spending even if the run crashed half way: money spent is money spent.
            append_ledger(settings.reviewbot_ledger_path, run_id="cli", kind="cli-review",
                          model=spec, usage=budget.usage)

    out = result.model_dump_json(indent=2)
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8")
    else:
        print(out)

    cov = result.coverage
    status = "COMPLETE" if cov.complete else "INCOMPLETE"
    print(
        f"\n{status}: {len(result.findings)} finding(s) kept, {len(result.dropped)} dropped; "
        f"passes {cov.passes_ok}/{cov.passes_total}; "
        f"{result.usage.input_tokens}+{result.usage.output_tokens} tokens; "
        f"₹{result.cost_inr:.3f}; {result.duration_ms / 1000:.1f}s; "
        f"{result.llm_attempts} attempts, {result.llm_reasks} re-asks, "
        f"{result.pacing_wait_s:.0f}s waiting for rate limits",
        file=sys.stderr,
    )
    if cov.injection_suspected:
        print("  WARNING: possible prompt-injection text found (see security findings)",
              file=sys.stderr)
    for f in cov.failures:
        print(f"  NOT REVIEWED: {f.stage} {f.unit_id or ''} {f.category or ''} "
              f"{', '.join(f.files)} -> {f.error[:120]}", file=sys.stderr)
    return 0 if cov.complete else 1


def _pr_from_event() -> tuple[str, int] | None:
    """Inside a GitHub Action: read the repo and PR number from the triggering event."""
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not Path(path).is_file():
        return None
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    pr = event.get("pull_request")
    if not pr:
        return None
    return event["repository"]["full_name"], int(pr["number"])


async def _pr(args: argparse.Namespace) -> int:
    """Review a GitHub PR and post the review (used by the GitHub Action and locally)."""
    from reviewbot.github.client import GitHubClient
    from reviewbot.github.review_pr import review_pull_request

    settings = Settings()
    log.set_enabled(not args.quiet)
    target = (args.repo, args.number) if args.repo and args.number else _pr_from_event()
    if target is None:
        print("give --repo owner/name and --number, or run inside a pull_request event",
              file=sys.stderr)
        return 2
    if settings.github_token is None:
        print("refusing to run: GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    owner, _, repo = target[0].partition("/")
    cfg = ReviewConfig(confidence_threshold=args.threshold, max_comments=args.max_comments,
                       max_concurrency=args.concurrency)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
        gh = GitHubClient(token=settings.github_token.get_secret_value(), http=http)
        try:
            outcome = await review_pull_request(
                gh, owner, repo, target[1], settings=settings, http=http, config=cfg,
                review_drafts=args.drafts, post=not args.no_post)
        except ConfigError as e:
            print(f"refusing to run: {e}", file=sys.stderr)
            return 2
    print(f"{outcome.status}: {outcome.detail}" +
          (f" -> {outcome.review_url}" if outcome.review_url else ""), file=sys.stderr)
    if args.out and outcome.result is not None:
        Path(args.out).write_text(outcome.result.model_dump_json(indent=2), encoding="utf-8")
    if outcome.status == "refused":
        return 2
    if outcome.result is not None and not outcome.result.coverage.complete:
        return 1  # posted, but honestly incomplete: make the CI step visibly not-green
    return 0


def main(argv: list[str] | None = None) -> int:
    log.utf8_console()
    parser = argparse.ArgumentParser(prog="reviewbot")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="review a unified diff file")
    r.add_argument("diff", help="path to a unified diff (e.g. from `git diff`)")
    r.add_argument("--out", help="write JSON result here (default: stdout)")
    r.add_argument("--model", help="provider:model-id, e.g. gemini:gemini-3.5-flash-lite")
    r.add_argument("--title", help="PR title (optional context)")
    r.add_argument("--body", help="PR description (optional context)")
    r.add_argument("--source-root", type=Path,
                   help="folder with the NEW version of the code, for extra context lines")
    r.add_argument("--threshold", type=float, default=ReviewConfig().confidence_threshold)
    r.add_argument("--max-comments", type=int, default=ReviewConfig().max_comments)
    r.add_argument("--concurrency", type=int, default=ReviewConfig().max_concurrency,
                   help="parallel LLM calls (use 1 on rate-limited free tiers)")
    r.add_argument("--budget-inr", type=float, help="cap for this run (default from env)")
    r.add_argument("--dry-run", action="store_true", help="plan + cost estimate, no LLM")
    r.add_argument("--quiet", action="store_true", help="no JSON logs on stderr")
    p = sub.add_parser("pr", help="review a GitHub pull request and post the review")
    p.add_argument("--repo", help="owner/name (default: from the Action's event)")
    p.add_argument("--number", type=int, help="PR number (default: from the Action's event)")
    p.add_argument("--threshold", type=float, default=ReviewConfig().confidence_threshold)
    p.add_argument("--max-comments", type=int, default=ReviewConfig().max_comments)
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--drafts", action="store_true", help="also review draft PRs")
    p.add_argument("--no-post", action="store_true", help="review but don't post")
    p.add_argument("--out", help="also write the JSON result here")
    p.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "review":
        return asyncio.run(_review(args))
    if args.cmd == "pr":
        return asyncio.run(_pr(args))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
