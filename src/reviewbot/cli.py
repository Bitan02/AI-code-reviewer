"""Command line: review a diff file and write JSON findings.

    reviewbot review change.diff --out findings.json
    reviewbot review change.diff --dry-run        # plan + worst-case cost, no LLM calls
"""

from __future__ import annotations

import argparse
import asyncio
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
from reviewbot.llm.client import GeminiClient, GroqClient, LLMClient
from reviewbot.llm.pacing import NoPacer, Pacer
from reviewbot.pipeline.runner import CATEGORIES, Deps, run_review

HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)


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


def _make_client(spec: str, settings: Settings, http: httpx.AsyncClient) -> LLMClient:
    provider, _, model = spec.partition(":")
    if provider == "groq":
        if settings.groq_api_key is None:
            sys.exit("GROQ_API_KEY is not set (put it in .env)")
        return GroqClient(model, settings.groq_api_key.get_secret_value(), http)
    if provider == "gemini":
        if settings.gemini_api_key is None:
            sys.exit("GEMINI_API_KEY is not set (put it in .env)")
        return GeminiClient(model, settings.gemini_api_key.get_secret_value(), http)
    sys.exit(f"unknown provider in model spec {spec!r}; use groq:<id> or gemini:<id>")


def _make_pacer(provider: str, settings: Settings) -> Pacer:
    if provider == "groq":
        return Pacer(tokens_per_minute=settings.reviewbot_groq_tpm,
                     requests_per_minute=settings.reviewbot_groq_rpm)
    if provider == "gemini":
        return Pacer(tokens_per_minute=settings.reviewbot_gemini_tpm,
                     requests_per_minute=settings.reviewbot_gemini_rpm)
    return NoPacer()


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
        client = _make_client(spec, settings, http)
        deps = Deps(client=client, budget=budget, source=source,
                    usd_inr=settings.reviewbot_usd_inr_rate,
                    pacer=_make_pacer(provider, settings))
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


def _utf8_console() -> None:
    # Windows consoles default to cp1252, which can't print "₹" (or non-ASCII code from a
    # diff). Switch to UTF-8 and never crash on an unprintable character.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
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
    args = parser.parse_args(argv)
    if args.cmd == "review":
        return asyncio.run(_review(args))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
