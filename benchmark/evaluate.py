"""Score saved benchmark results: judge near-truth findings, compute metrics, write tables.

    uv run python -I benchmark/evaluate.py            # judge (cached) + metrics
    uv run python -I benchmark/evaluate.py --no-judge # metrics from cached verdicts only

Reads   benchmark/results/raw/<variant>/*.json, benchmark/data/cases.jsonl
Writes  benchmark/results/judgments.jsonl   judge verdicts (cache; committed)
        benchmark/results/summary.json      all metrics (README numbers come from here)
        benchmark/results/per_case.json     per case outcome (for failure analysis)
        benchmark/results/RESULTS.md        tables generated from summary.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from reviewbot.bench.dataset import BenchCase
from reviewbot.bench.judge import JUDGE_PROMPT_VERSION, JudgeVerdict, build_user
from reviewbot.bench.judge import SYSTEM as JUDGE_SYSTEM
from reviewbot.bench.scoring import (
    CaseOutcome,
    final_findings,
    finding_key,
    near_truth,
    score_case,
    summarize,
)
from reviewbot.config import Settings
from reviewbot.llm.budget import BudgetTracker, append_ledger, load_price, run_cap_usd
from reviewbot.llm.factory import HTTP_TIMEOUT, make_client, make_pacer, split_spec
from reviewbot.llm.structured import call_structured
from reviewbot.models import Finding, ReviewResult
from reviewbot.prompts import new_nonce

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
RESULTS = ROOT / "benchmark" / "results"
JUDGMENTS = RESULTS / "judgments.jsonl"

JUDGE_MODEL = "gemini:gemini-3.5-flash-lite"
# Confidence thresholds evaluated offline on the same raw findings (free). 0.6 is the
# product default; the sweep shows the trade-off between catching bugs and noise.
PRODUCT_THRESHOLD = 0.6
THRESHOLDS = [0.0, 0.6, 0.8, 0.9, 1.0]
FILTERS = {f"t={t:.1f}": t for t in THRESHOLDS}
MAX_COMMENTS = 15


def load_cases() -> dict[str, BenchCase]:
    lines = (DATA / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    return {c.id: c for c in (BenchCase.model_validate_json(x) for x in lines if x.strip())}


def load_raw(variant: str) -> dict[str, ReviewResult]:
    out = {}
    for p in sorted((RESULTS / "raw" / variant).glob("*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        out[rec["case_id"]] = ReviewResult.model_validate(rec["result"])
    return out


def reviewer_models(variant: str) -> dict[str, int]:
    """How many saved cases each reviewer model produced (the benchmark can mix models)."""
    counts: dict[str, int] = {}
    for p in sorted((RESULTS / "raw" / variant).glob("*.json")):
        model = json.loads(p.read_text(encoding="utf-8")).get("model", "unknown")
        counts[model] = counts.get(model, 0) + 1
    return counts


def load_verdicts() -> dict[str, dict[str, Any]]:
    if not JUDGMENTS.exists():
        return {}
    rows = [json.loads(x) for x in JUDGMENTS.read_text(encoding="utf-8").splitlines() if x]
    return {r["key"]: r for r in rows}


async def judge_missing(candidates: list[tuple[BenchCase, Finding]],
                        cache: dict[str, dict[str, Any]]) -> None:
    todo = [(c, f) for c, f in candidates if finding_key(c.id, f) not in cache]
    print(f"judge: {len(candidates)} candidate(s), {len(todo)} not yet judged", file=sys.stderr)
    if not todo:
        return
    settings = Settings()
    provider, model = split_spec(JUDGE_MODEL)
    cap = run_cap_usd(run_budget_inr=20, total_budget_inr=settings.reviewbot_total_budget_inr,
                      usd_inr=settings.reviewbot_usd_inr_rate,
                      ledger_path=settings.reviewbot_ledger_path)
    budget = BudgetTracker(load_price(settings.reviewbot_pricing_path, provider, model), cap)
    pacer = make_pacer(provider, settings)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
        client = make_client(JUDGE_MODEL, settings, http)
        try:
            with JUDGMENTS.open("a", encoding="utf-8") as fh:
                for case, f in todo:
                    build = DATA / "build" / case.id
                    r = await call_structured(
                        client, budget, JudgeVerdict, system=JUDGE_SYSTEM,
                        user=build_user(
                            fix_diff=(build / "fix.diff").read_text(encoding="utf-8"),
                            fix_message=(build / "message.txt").read_text(encoding="utf-8"),
                            finding=f, nonce=new_nonce()),
                        max_output_tokens=600, pacer=pacer)
                    key = finding_key(case.id, f)
                    row: dict[str, Any] = {
                        "key": key, "case_id": case.id, "file": f.file, "line": f.line,
                        "category": f.category.value, "title": f.title,
                        "explanation": f.explanation, "matches": r.value.matches,
                        "reasoning": r.value.reasoning,
                        "judge": f"{JUDGE_MODEL} ({r.served_model})",
                        "judge_prompt": JUDGE_PROMPT_VERSION}
                    cache[key] = row
                    fh.write(json.dumps(row) + "\n")
                    fh.flush()
        finally:
            append_ledger(settings.reviewbot_ledger_path, run_id="judge", kind="judge",
                          model=JUDGE_MODEL, usage=budget.usage)
    print(f"judge cost: Rs {budget.usage.cost_usd * settings.reviewbot_usd_inr_rate:.3f}",
          file=sys.stderr)


Row = tuple[str, Callable[[dict[str, Any]], str]]

MAIN_ROWS: list[Row] = [
    ("Bugs caught (near fix + judge agrees)",
     lambda s: f"{s['bugs_caught']}/{s['bug_cases']} ({s['detection_rate']:.0%}, "
               f"95% CI {s['detection_ci95'][0]:.0%}–{s['detection_ci95'][1]:.0%})"),
    ("Bugs with a comment exactly on a fix line",
     lambda s: f"{s['bugs_hit_exact_line']}/{s['bug_cases']}"),
    ("False alarms per clean PR", lambda s: f"{s['false_alarms_per_clean_pr']:.2f}"),
    ("Clean PRs with zero comments",
     lambda s: f"{s['clean_prs_with_zero_findings']}/{s['clean_cases']}"),
    ("Precision (matched / all comments)", lambda s: f"{s['precision']:.0%}"),
    ("Cost per review (₹)", lambda s: f"{s['cost_inr_per_review']:.3f}"),
    ("Latency per review, s (excl. rate-limit waits)",
     lambda s: f"{s['latency_s_excl_rate_limit_wait']:.1f}"),
    ("Incomplete reviews", lambda s: str(s["incomplete_cases"])),
]


def md_table(variants: dict[str, dict[str, Any]], cols: list[str], rows: list[Row]) -> str:
    nl = "\n"
    head = "| Metric | " + " | ".join(cols) + " |" + nl + "|---|" + "---|" * len(cols) + nl
    body = "".join("| " + name + " | " + " | ".join(fn(variants[c]) for c in cols) + " |" + nl
                   for name, fn in rows)
    return head + body


def sweep_table(variants: dict[str, dict[str, Any]]) -> str:
    nl = "\n"
    out = ("| Confidence threshold | multi: bugs caught | multi: false alarms / clean PR "
           "| single: bugs caught | single: false alarms / clean PR |" + nl
           + "|---|---|---|---|---|" + nl)
    for name in FILTERS:
        m, s = variants[f"multi/{name}"], variants[f"single/{name}"]
        out += (f"| {name[2:]} | {m['bugs_caught']}/{m['bug_cases']} | "
                f"{m['false_alarms_per_clean_pr']:.2f} | {s['bugs_caught']}/{s['bug_cases']} | "
                f"{s['false_alarms_per_clean_pr']:.2f} |" + nl)
    return out


def render(summary: dict[str, Any]) -> str:
    v = summary["variants"]
    product = f"t={PRODUCT_THRESHOLD:.1f}"
    return (
        "## Multi-stage pipeline vs single prompt "
        f"(confidence threshold {PRODUCT_THRESHOLD})\n\n"
        + md_table(v, [f"multi/{product}", f"single/{product}"], MAIN_ROWS)
        + "\n## Confidence threshold sweep (same raw findings, re-filtered offline)\n\n"
        + sweep_table(v)
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-judge", action="store_true")
    args = ap.parse_args()
    cases = load_cases()
    raws = {v: load_raw(v) for v in ("multi", "single")}

    finals: dict[str, dict[str, list[Finding]]] = {}
    candidates: dict[str, tuple[BenchCase, Finding]] = {}
    for variant, results in raws.items():
        for fname, threshold in FILTERS.items():
            label = f"{variant}/{fname}"
            finals[label] = {}
            for cid, res in results.items():
                case = cases[cid]
                diff = (DATA / "build" / cid / "pr.diff").read_text(encoding="utf-8")
                fs = final_findings(res.raw_findings, diff, threshold=threshold,
                                    max_comments=MAX_COMMENTS)
                finals[label][cid] = fs
                for f in fs:
                    if case.kind == "bug" and near_truth(f, case):
                        candidates[finding_key(cid, f)] = (case, f)

    cache = load_verdicts()
    if not args.no_judge:
        asyncio.run(judge_missing(list(candidates.values()), cache))
    verdicts = {k: bool(v["matches"]) for k, v in cache.items()}
    unjudged = [k for k in candidates if k not in verdicts]

    summary: dict[str, Any] = {"variants": {}, "unjudged_candidates": len(unjudged),
                               "judge": JUDGE_MODEL, "judge_prompt": JUDGE_PROMPT_VERSION,
                               "max_comments": MAX_COMMENTS,
                               "thresholds": FILTERS,
                               "reviewer_models": {v: reviewer_models(v) for v in raws}}
    per_case: dict[str, list[dict[str, Any]]] = {}
    for label, by_case in finals.items():
        variant = label.split("/")[0]
        outcomes: list[CaseOutcome] = []
        for cid, fs in by_case.items():
            res = raws[variant][cid]
            outcomes.append(score_case(
                cases[cid], fs, verdicts, complete=res.coverage.complete,
                cost_inr=res.cost_inr, duration_s=res.duration_ms / 1000,
                pacing_wait_s=res.pacing_wait_s))
        summary["variants"][label] = summarize(outcomes)
        per_case[label] = [o.__dict__ for o in outcomes]

    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (RESULTS / "per_case.json").write_text(json.dumps(per_case, indent=1), encoding="utf-8")
    models_md = "## Reviewer models used (cases per model)\n\n" + "".join(
        f"- {v}: " + ", ".join(f"`{m}` × {n}" for m, n in sorted(ms.items())) + "\n"
        for v, ms in summary["reviewer_models"].items()) + "\n"
    (RESULTS / "RESULTS.md").write_text(
        "# Benchmark results\n\nGenerated by `benchmark/evaluate.py` from "
        "`benchmark/results/raw/`. Do not edit by hand.\n\n" + models_md + render(summary)
        + f"\nUnjudged candidates: {len(unjudged)}\n", encoding="utf-8")
    print(render(summary))
    return 0


if __name__ == "__main__":
    from reviewbot.log import utf8_console

    utf8_console()
    raise SystemExit(main())
