"""How much did fixing the judge prompt (v1 -> v2) change the verdicts and the headline?

    uv run python -I benchmark/compare_judges.py

Reads   benchmark/results/judgments_v1.jsonl (old prompt) and judgments.jsonl (current)
Writes  benchmark/results/judge_v1_vs_v2.json

Both numbers are published on purpose: the grader was changed after results were seen, so
the effect of that change has to be visible. Human labels (judge_validation.py) decide which
judge is closer to the truth.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmark" / "results"
LABEL = "multi/t=0.6"


def load(name: str) -> dict[str, dict[str, Any]]:
    path = RESULTS / name
    return {r["key"]: r for r in (json.loads(x) for x in
            path.read_text(encoding="utf-8").splitlines() if x)}


def main() -> int:
    v1, v2 = load("judgments_v1.jsonl"), load("judgments.jsonl")
    both = sorted(set(v1) & set(v2))
    flips = [{"key": k, "case_id": v2[k]["case_id"], "title": v2[k]["title"],
              "v1": v1[k]["matches"], "v2": v2[k]["matches"]}
             for k in both if v1[k]["matches"] != v2[k]["matches"]]
    caught: dict[str, set[str]] = {"v1": set(), "v2": set()}
    for name, verdicts in (("v1", v1), ("v2", v2)):
        for k in both:
            if verdicts[k]["matches"]:
                caught[name].add(verdicts[k]["case_id"])
    out = {
        "findings_judged_by_both": len(both),
        "yes_v1": sum(v1[k]["matches"] for k in both),
        "yes_v2": sum(v2[k]["matches"] for k in both),
        "flipped_no_to_yes": sum(1 for f in flips if f["v2"]),
        "flipped_yes_to_no": sum(1 for f in flips if not f["v2"]),
        "bug_cases_with_a_match_v1": len(caught["v1"]),
        "bug_cases_with_a_match_v2": len(caught["v2"]),
        "note": "Counts over findings judged by both prompts (all variants and thresholds). "
                f"Headline detection uses {LABEL} in summary.json, judged with v2.",
        "flips": flips,
    }
    (RESULTS / "judge_v1_vs_v2.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "flips"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
