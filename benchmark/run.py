"""Run a reviewer variant over every benchmark case and save the raw results.

    uv run python -I benchmark/run.py --variant multi
    uv run python -I benchmark/run.py --variant single

Resumable: a case whose result file exists and is complete is skipped, so you can stop and
rerun at any time (e.g. the next day, after a daily rate limit) without paying twice.

Stops cleanly (without saving the half-done case) when:
- the provider's *daily* quota is hit (retrying minutes later won't help),
- the run budget or the project budget would be exceeded.
Incomplete cases for other reasons are saved, so they show up honestly in the metrics; use
--retry-incomplete to try those again.

Output: benchmark/results/raw/<variant>/<case id>.json (committed: metrics are recomputed
from these files, so anyone can check the numbers without paying for LLM calls).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

from reviewbot import log
from reviewbot.bench.dataset import BenchCase
from reviewbot.config import ReviewConfig, Settings
from reviewbot.llm.budget import (
    BudgetExceededError,
    BudgetTracker,
    append_ledger,
    load_price,
    run_cap_usd,
)
from reviewbot.llm.factory import HTTP_TIMEOUT, make_client, make_pacer, split_spec
from reviewbot.models import ReviewResult
from reviewbot.pipeline.runner import Deps, run_review

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
RAW = ROOT / "benchmark" / "results" / "raw"

DAILY_LIMIT_HINTS = ("per day", "(TPD)", "(RPD)", "daily")


def load_cases() -> list[BenchCase]:
    lines = (DATA / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    return [BenchCase.model_validate_json(x) for x in lines if x.strip()]


def daily_limit_hit(result: ReviewResult) -> bool:
    return any("429" in f.error and any(h in f.error for h in DAILY_LIMIT_HINTS)
               for f in result.coverage.failures)


def budget_hit(result: ReviewResult) -> bool:
    return any("BudgetExceeded" in f.error for f in result.coverage.failures)


def source_for(case: BenchCase):  # type: ignore[no-untyped-def]
    head = (DATA / "build" / case.id / "head.py").read_text(encoding="utf-8")
    lines = head.splitlines()
    return lambda path: lines if path == case.file else None


async def main_async(args: argparse.Namespace) -> int:
    settings = Settings()
    spec = args.model or settings.reviewbot_reviewer_model
    provider, model = split_spec(spec)
    cfg = ReviewConfig(mode=args.variant, max_concurrency=args.concurrency)
    out_dir = RAW / args.variant
    out_dir.mkdir(parents=True, exist_ok=True)

    cases = load_cases()
    if args.only:
        cases = [c for c in cases if c.id in set(args.only)]
    todo = []
    for c in cases:
        path = out_dir / f"{c.id}.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["result"]["coverage"]["complete"] or not args.retry_incomplete:
                continue
        todo.append(c)
    if args.limit:
        todo = todo[: args.limit]
    print(f"{args.variant}: {len(todo)} case(s) to run, {len(cases) - len(todo)} already done",
          file=sys.stderr)

    price = load_price(settings.reviewbot_pricing_path, provider, model)
    pacer = make_pacer(provider, settings)  # shared by all cases: limits are per minute
    log.set_enabled(args.verbose)
    done = 0
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
        client = make_client(spec, settings, http)
        for case in todo:
            try:
                cap = run_cap_usd(run_budget_inr=args.case_budget_inr,
                                  total_budget_inr=settings.reviewbot_total_budget_inr,
                                  usd_inr=settings.reviewbot_usd_inr_rate,
                                  ledger_path=settings.reviewbot_ledger_path)
            except BudgetExceededError as e:
                print(f"STOP: {e}", file=sys.stderr)
                return 3
            budget = BudgetTracker(price, cap)
            diff = (DATA / "build" / case.id / "pr.diff").read_text(encoding="utf-8")
            t0 = time.monotonic()
            deps = Deps(client=client, budget=budget, source=source_for(case),
                        usd_inr=settings.reviewbot_usd_inr_rate, pacer=pacer)
            try:
                result = await run_review(diff, deps, config=cfg)
            finally:
                append_ledger(settings.reviewbot_ledger_path, run_id=case.id,
                              kind=f"bench-{args.variant}", model=spec, usage=budget.usage)
            if daily_limit_hit(result):
                print(f"STOP at {case.id}: provider daily limit reached; rerun later to "
                      "resume (this case was not saved).", file=sys.stderr)
                return 4
            if budget_hit(result):
                print(f"STOP at {case.id}: budget cap reached (not saved).", file=sys.stderr)
                return 3
            record = {"case_id": case.id, "variant": args.variant, "model": spec,
                      "result": result.model_dump(mode="json")}
            (out_dir / f"{case.id}.json").write_text(json.dumps(record, indent=1),
                                                     encoding="utf-8")
            done += 1
            cov = result.coverage
            print(f"[{done}/{len(todo)}] {case.id}: "
                  f"{'ok' if cov.complete else 'INCOMPLETE'} "
                  f"{len(result.findings)} kept / {len(result.raw_findings)} raw, "
                  f"Rs {result.cost_inr:.3f}, {time.monotonic() - t0:.0f}s", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=["multi", "single"], required=True)
    ap.add_argument("--model", help="provider:model (default: REVIEWBOT_REVIEWER_MODEL)")
    ap.add_argument("--only", nargs="*", help="case ids to run")
    ap.add_argument("--limit", type=int, help="run at most N cases this time")
    ap.add_argument("--retry-incomplete", action="store_true")
    ap.add_argument("--case-budget-inr", type=float, default=5.0)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--verbose", action="store_true", help="JSON logs on stderr")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    from reviewbot.log import utf8_console

    utf8_console()
    raise SystemExit(main())
