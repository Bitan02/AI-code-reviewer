"""Validate the LLM judge against human labels.

    uv run python -I benchmark/judge_validation.py sheet   # make the labeling sheet
    (fill in benchmark/labels/judge_labels.csv: yes / no per row)
    uv run python -I benchmark/judge_validation.py score --labeler "Your Name"
    uv run python -I benchmark/judge_validation.py score --labeler "Model X" --ai-labeler

`--labeler` is required and is published with the result, so the README can never call
labels "human" when a model wrote them.

The sheet hides the judge's verdict, so the human labels independently. The sample is
balanced (up to 10 judged "match" + 10 judged "no match"), otherwise a judge that always says
"no" could look accurate just because most findings don't match.

Writes benchmark/results/judge_validation.json.
"""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
RESULTS = ROOT / "benchmark" / "results"
LABELS = ROOT / "benchmark" / "labels" / "judge_labels.csv"
SHEET = DATA / "build" / "JUDGE_LABELING.md"
SEED = 11
N_EACH = 10


def load_judgments() -> list[dict[str, object]]:
    path = RESULTS / "judgments.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def make_sheet() -> None:
    if LABELS.exists():
        with LABELS.open(encoding="utf-8") as fh:
            if any((row.get("label") or "").strip() for row in csv.DictReader(fh)):
                # Never wipe human work: run_until_done.py calls `sheet` on every run.
                print(f"{LABELS} already has labels; not overwriting it or the sheet.")
                return
    rows = load_judgments()
    rng = random.Random(SEED)
    yes = [r for r in rows if r["matches"]]
    no = [r for r in rows if not r["matches"]]
    rng.shuffle(yes)
    rng.shuffle(no)
    # Balanced where possible; if one side has fewer than 10, top up from the other to 20.
    k_no = min(N_EACH, len(no))
    k_yes = min(2 * N_EACH - k_no, len(yes))
    if k_yes + k_no < 2 * N_EACH:
        k_no = min(2 * N_EACH - k_yes, len(no))
    sample = yes[:k_yes] + no[:k_no]
    rng.shuffle(sample)  # don't let order reveal the verdict

    lines = [
        "# Judge validation: label 20 reviewer comments",
        "",
        "For each item, read the developer's real fix and the reviewer's comment. Answer:",
        "",
        "Important: the reviewer saw the change that *introduced* the bug, which is the fix",
        "below *reversed*. If the fix adds a line, the reviewer saw a PR removing it, so",
        "'this PR removes X' is the right reading when the fix adds X back.",
        "",
        "**does the comment identify the actual bug that the fix addresses?**",
        "(It doesn't need to propose the same fix. Generic advice like 'add tests' or",
        "'validate input' without naming the defect = no.)",
        "",
        f"Write `yes` or `no` in the `label` column of `{LABELS.relative_to(ROOT)}`.",
        "",
    ]
    for i, r in enumerate(sample, start=1):
        build = DATA / "build" / str(r["case_id"])
        lines += [
            "---", "", f"## {i}. `{r['case_id']}` (key `{r['key']}`)", "",
            "Developer's fix message:", "```text",
            (build / "message.txt").read_text(encoding="utf-8").strip()[:600], "```", "",
            "Developer's fix (buggy → fixed):", "```diff",
            (build / "fix.diff").read_text(encoding="utf-8").strip(), "```", "",
            f"**Reviewer's comment on the bug-introducing PR** (line {r['line']}, "
            f"{r['category']}):", "",
            f"> **{r['title']}**", ">",
            *[f"> {ln}" for ln in str(r["explanation"]).splitlines()], "",
        ]
    SHEET.write_text("\n".join(lines), encoding="utf-8")
    LABELS.parent.mkdir(parents=True, exist_ok=True)
    with LABELS.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["item", "key", "case_id", "label"])
        for i, r in enumerate(sample, start=1):
            w.writerow([i, r["key"], r["case_id"], ""])
    print(f"sheet: {SHEET}\nlabels to fill: {LABELS}\n"
          f"sample: {k_yes} judged match, {k_no} judged no match")


def cohen_kappa(a: list[bool], b: list[bool]) -> float:
    n = len(a)
    observed = sum(x == y for x, y in zip(a, b, strict=True)) / n
    pa, pb = sum(a) / n, sum(b) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def agreement_with(human: list[bool], judge: list[bool]) -> dict[str, float]:
    return {"agreement": round(sum(h == j for h, j in zip(human, judge, strict=True))
                               / len(human), 4),
            "cohen_kappa": round(cohen_kappa(human, judge), 4)}


def score(labeler: str, ai_labeler: bool) -> int:
    verdicts = {str(r["key"]): bool(r["matches"]) for r in load_judgments()}
    v1_path = RESULTS / "judgments_v1.jsonl"
    v1 = ({json.loads(x)["key"]: bool(json.loads(x)["matches"])
           for x in v1_path.read_text(encoding="utf-8").splitlines() if x}
          if v1_path.exists() else {})
    with LABELS.open(encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh)]
    labeled = [r for r in rows if r["label"].strip().lower() in ("yes", "no")]
    if len(labeled) < len(rows):
        print(f"{len(rows) - len(labeled)} row(s) not labeled yet", file=sys.stderr)
    if not labeled:
        return 1
    human = [r["label"].strip().lower() == "yes" for r in labeled]
    judge = [verdicts[r["key"]] for r in labeled]
    tp = sum(h and j for h, j in zip(human, judge, strict=True))
    tn = sum(not h and not j for h, j in zip(human, judge, strict=True))
    fp = sum(j and not h for h, j in zip(human, judge, strict=True))
    fn = sum(h and not j for h, j in zip(human, judge, strict=True))
    out = {
        "labeler": labeler,
        "labeler_is_human": not ai_labeler,
        "n": len(labeled),
        "agreement": round((tp + tn) / len(labeled), 4),
        "cohen_kappa": round(cohen_kappa(human, judge), 4),
        "confusion": {"judge_yes_label_yes": tp, "judge_no_label_no": tn,
                      "judge_yes_label_no": fp, "judge_no_label_yes": fn},
        "disagreements": [r["key"] for r, h, j in zip(labeled, human, judge, strict=True)
                          if h != j],
    }
    # The same human labels against the old (v1) judge, where it judged the same finding.
    both = [(h, v1[r["key"]]) for r, h in zip(labeled, human, strict=True) if r["key"] in v1]
    if both:
        out["judge_v1_on_same_items"] = {"n": len(both), **agreement_with(
            [h for h, _ in both], [j for _, j in both])}
    (RESULTS / "judge_validation.json").write_text(json.dumps(out, indent=2),
                                                   encoding="utf-8")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    from reviewbot.log import utf8_console

    utf8_console()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "sheet":
        make_sheet()
    elif cmd == "score":
        import argparse

        ap = argparse.ArgumentParser(prog="judge_validation.py score")
        ap.add_argument("--labeler", required=True, help="who wrote the labels")
        ap.add_argument("--ai-labeler", action="store_true",
                        help="the labels were written by an AI model, not a human")
        a = ap.parse_args(sys.argv[2:])
        raise SystemExit(score(a.labeler, a.ai_labeler))
    else:
        print(__doc__)
