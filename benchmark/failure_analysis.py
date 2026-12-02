"""Group the multi-stage reviewer's misses and write a worksheet for the failure analysis.

    uv run python -I benchmark/failure_analysis.py

Reads   benchmark/results/per_case.json, raw results, judgments.jsonl, data/build/<case>/
Writes  benchmark/results/miss_breakdown.json      counts per miss type (committed)
        benchmark/data/build/FAILURE_WORKSHEET.md  every miss with diff, fix and findings
                                                   (not committed: contains upstream code)

Miss types (for the product setting, multi-stage at the product threshold):
- silent:        no comment at all on the PR
- elsewhere:     comments, but none within ±3 lines of the fix
- wrong_reason:  a comment near the fix, but the judge says it describes something else
- filtered:      the right comment existed in the raw findings but was dropped
                 (threshold, cap or dedupe), i.e. the model found it and we threw it away

docs/FAILURE_ANALYSIS.md discusses three concrete misses picked from the worksheet.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from reviewbot.bench.dataset import BenchCase
from reviewbot.bench.scoring import final_findings, finding_key, near_truth
from reviewbot.models import Finding, ReviewResult

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
RESULTS = ROOT / "benchmark" / "results"
LABEL = "multi/t=0.6"
THRESHOLD = 0.6


def main() -> int:
    cases = {c.id: c for c in (BenchCase.model_validate_json(x) for x in
             (DATA / "cases.jsonl").read_text(encoding="utf-8").splitlines() if x.strip())}
    per_case = json.loads((RESULTS / "per_case.json").read_text(encoding="utf-8"))[LABEL]
    verdicts: dict[str, dict[str, Any]] = {}
    for line in (RESULTS / "judgments.jsonl").read_text(encoding="utf-8").splitlines():
        if line:
            row = json.loads(line)
            verdicts[row["key"]] = row

    kinds: Counter[str] = Counter()
    # Misses where the model *did* write another comment near the fix that aggregation
    # dropped (usually as a duplicate of a higher-confidence comment on the same line).
    dropped_near: list[str] = []
    sheet = ["# Failure worksheet (generated, not committed)", ""]
    for o in per_case:
        if o["kind"] != "bug" or o["caught"]:
            continue
        case = cases[o["case_id"]]
        rec = json.loads((RESULTS / "raw" / "multi" / f"{case.id}.json")
                         .read_text(encoding="utf-8"))
        res = ReviewResult.model_validate(rec["result"])
        build = DATA / "build" / case.id
        diff = (build / "pr.diff").read_text(encoding="utf-8")
        kept = final_findings(res.raw_findings, diff, threshold=THRESHOLD, max_comments=15)
        near_kept = [f for f in kept if near_truth(f, case)]
        near_raw = [f for f in res.raw_findings if near_truth(f, case)]
        if not kept:
            kind = "silent"
        elif near_kept:
            kind = "wrong_reason"
        else:
            kind = "elsewhere"
        if kind != "wrong_reason" and near_raw:
            kind = "filtered"
        kinds[kind] += 1
        kept_keys = {finding_key(case.id, f) for f in kept}
        if any(finding_key(case.id, f) not in kept_keys for f in near_raw):
            dropped_near.append(case.id)

        def show(f: Finding, cid: str = case.id) -> str:
            v = verdicts.get(finding_key(cid, f))
            judged = f" — judge: {v['matches']} ({v['reasoning']})" if v else ""
            return (f"- `{f.file}:{f.line}` [{f.category.value}, conf {f.confidence:.2f}] "
                    f"{f.title}{judged}")

        sheet += [f"## {case.id} — {kind}", "",
                  f"Upstream fix: {case.repo_url}/commit/{case.base_sha}", "",
                  f"Truth lines: {case.file} {case.truth_lines}", "",
                  "Fix message:", "```", (build / "message.txt").read_text(
                      encoding="utf-8").strip()[:800], "```", "",
                  "Fix (what the developers changed):", "```diff",
                  (build / "fix.diff").read_text(encoding="utf-8")[:3000], "```", "",
                  "PR shown to the reviewer:", "```diff", diff[:3000], "```", "",
                  "Kept comments:", *(show(f) for f in kept), "",
                  "Raw findings (before aggregation):", *(show(f) for f in res.raw_findings),
                  ""]

    misses = sum(kinds.values())
    out = {"variant": LABEL, "misses": misses, "by_type": dict(sorted(kinds.items())),
           "misses_with_a_dropped_comment_near_the_fix": dropped_near}
    (RESULTS / "miss_breakdown.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    (DATA / "build" / "FAILURE_WORKSHEET.md").write_text("\n".join(sheet), encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    from reviewbot.log import utf8_console

    utf8_console()
    raise SystemExit(main())
