"""Benchmark scoring: pure functions from saved raw results (+ judge verdicts) to metrics.

Definitions (these are the numbers in the README, so they must be exact):
- Final findings: the saved *raw* findings re-aggregated offline with a given confidence
  threshold (0.6 = "filter on", 0.0 = "filter off") and the same cap. Re-aggregating offline
  is what makes the filter ablation free.
- Near truth: same file, and the finding's line within ±3 of any truth line. On this
  benchmark's small diffs (median 7 commentable lines) ±3 covers most of the diff, so
  "located" is weak on its own; exact-line hits are reported too, and the judge decides.
- Caught bug: at least one final finding is near truth AND the judge says its explanation
  matches the real bug. (Near truth alone is reported too, as "located".)
- False alarms per clean PR: final findings on clean cases / number of clean cases. Every
  finding on a clean PR counts as a false alarm.
- Precision: matched findings / all final findings (bug and clean cases). Findings on bug
  cases that don't match the real bug count as non-matches, even if they might point at some
  other real issue: strict, and stated as such.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from reviewbot.bench.dataset import BenchCase
from reviewbot.diff.parse import parse_diff
from reviewbot.models import Finding
from reviewbot.pipeline.aggregate import aggregate

LINE_TOLERANCE = 3


def commentable_map(pr_diff: str) -> dict[str, set[int]]:
    return {f.path: f.commentable_lines() for f in parse_diff(pr_diff) if f.new_path}


def final_findings(raw: list[Finding], pr_diff: str, *, threshold: float,
                   max_comments: int) -> list[Finding]:
    kept, _ = aggregate(raw, commentable_map(pr_diff), threshold=threshold,
                        max_comments=max_comments)
    return kept


def near_truth(f: Finding, case: BenchCase) -> bool:
    return f.file == case.file and any(abs(f.line - t) <= LINE_TOLERANCE
                                       for t in case.truth_lines)


def finding_key(case_id: str, f: Finding) -> str:
    """Stable id for caching judge verdicts: same finding text -> same verdict, no re-pay."""
    raw = "\x1f".join([case_id, f.file, str(f.line), f.title, f.explanation])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a proportion. Honest error bars for n=40."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class CaseOutcome:
    case_id: str
    kind: str
    complete: bool
    findings: int
    located: bool
    exact_line: bool  # some finding sits exactly on a truth line
    caught: bool
    matched_findings: int
    cost_inr: float
    duration_s: float
    pacing_wait_s: float


def score_case(case: BenchCase, findings: list[Finding], verdicts: dict[str, bool], *,
               complete: bool, cost_inr: float, duration_s: float, pacing_wait_s: float
               ) -> CaseOutcome:
    near = [f for f in findings if near_truth(f, case)] if case.kind == "bug" else []
    matched = [f for f in near if verdicts.get(finding_key(case.id, f)) is True]
    return CaseOutcome(
        case_id=case.id, kind=case.kind, complete=complete, findings=len(findings),
        located=bool(near), exact_line=any(f.line in case.truth_lines for f in near),
        caught=bool(matched), matched_findings=len(matched),
        cost_inr=cost_inr, duration_s=duration_s, pacing_wait_s=pacing_wait_s,
    )


def summarize(outcomes: list[CaseOutcome]) -> dict[str, float | int | list[float]]:
    bugs = [o for o in outcomes if o.kind == "bug"]
    cleans = [o for o in outcomes if o.kind == "clean"]
    caught = sum(o.caught for o in bugs)
    total_findings = sum(o.findings for o in outcomes)
    matched = sum(o.matched_findings for o in outcomes)
    n = len(outcomes) or 1
    lo, hi = wilson(caught, len(bugs))
    return {
        "bug_cases": len(bugs),
        "clean_cases": len(cleans),
        "incomplete_cases": sum(not o.complete for o in outcomes),
        "bugs_located": sum(o.located for o in bugs),
        "bugs_hit_exact_line": sum(o.exact_line for o in bugs),
        "bugs_caught": caught,
        "detection_rate": round(caught / len(bugs), 4) if bugs else 0.0,
        "detection_ci95": [round(lo, 4), round(hi, 4)],
        "false_alarms_per_clean_pr": round(sum(o.findings for o in cleans) / len(cleans), 3)
        if cleans else 0.0,
        "clean_prs_with_zero_findings": sum(o.findings == 0 for o in cleans),
        "total_findings": total_findings,
        "matched_findings": matched,
        "precision": round(matched / total_findings, 4) if total_findings else 0.0,
        "cost_inr_per_review": round(sum(o.cost_inr for o in outcomes) / n, 4),
        "latency_s_per_review": round(sum(o.duration_s for o in outcomes) / n, 2),
        "latency_s_excl_rate_limit_wait": round(
            sum(o.duration_s - o.pacing_wait_s for o in outcomes) / n, 2),
    }
