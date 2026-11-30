"""Make a sheet for the human check of 10 random benchmark cases (5 bug, 5 clean).

    uv run python -I benchmark/make_review_sheet.py

Writes benchmark/data/build/REVIEW_SAMPLES.md (git-ignored: it contains upstream code).
"""

from __future__ import annotations

import random
from collections import Counter
from pathlib import Path

from reviewbot.bench.dataset import BenchCase
from reviewbot.diff.parse import parse_diff

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
SEED = 7  # different from the build seed, so the sample isn't biased by build order


def numbered(diff: str, truth: set[int]) -> str:
    out = []
    for f in parse_diff(diff):
        for h in f.hunks:
            out.append(f"@@ -{h.old_start},{h.old_len} +{h.new_start},{h.new_len} @@ "
                       f"{h.section}".rstrip())
            for ln in h.lines:
                mark = {"add": "+", "del": "-", "context": " "}[ln.kind]
                num = f"{ln.new_line:>5}" if ln.new_line else "     "
                star = " <== TRUTH" if ln.new_line in truth else ""
                out.append(f"{num} {mark} {ln.content}{star}")
    return "\n".join(out)


def main() -> None:
    cases = [BenchCase.model_validate_json(line)
             for line in (DATA / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    bugs = [c for c in cases if c.kind == "bug"]
    cleans = [c for c in cases if c.kind == "clean"]
    rng = random.Random(SEED)
    sample = rng.sample(bugs, min(5, len(bugs))) + rng.sample(cleans, min(5, len(cleans)))

    lines = ["# Benchmark sample check (10 cases)", ""]
    lines += [f"Dataset: {len(bugs)} bug cases, {len(cleans)} clean cases.", ""]
    per_project = Counter(c.project for c in bugs)
    lines += ["Bugs per project: " + ", ".join(f"{p} {n}" for p, n in sorted(per_project.items())),
              ""]
    not_parent = [c.id for c in bugs if c.buggy_is_parent_of_fixed is False]
    lines += [f"Bug cases where BUGGY is not the direct parent of FIXED: {not_parent or 'none'}",
              ""]
    lines += [
        "## What to check",
        "",
        "For each **bug** case:",
        "1. Open the fix link. Is it really a bug fix (not a refactor or feature)?",
        "2. Does the diff below (fixed → buggy) show the change that introduces that bug?",
        "3. Are the `<== TRUTH` lines where you'd expect a reviewer to point?",
        "",
        "For each **clean** case:",
        "1. Open the commit link. Is it an ordinary change, not a bug fix in disguise?",
        "2. Do you see an obvious bug it introduces? (It should look bug-free.)",
        "",
        "Reply in chat like: `1 ok, 2 ok, 3 truth lines off by one, ... 8 is actually a fix`.",
        "",
    ]
    for i, c in enumerate(sample, start=1):
        build = DATA / "build" / c.id
        diff = (build / "pr.diff").read_text(encoding="utf-8")
        lines += ["---", "", f"## {i}. `{c.id}` ({c.kind})", ""]
        if c.kind == "bug":
            lines += [
                f"- Project: {c.project}, BugsInPy bug #{c.bugsinpy_id}",
                f"- Fix commit: {c.repo_url}/commit/{c.base_sha}",
                f"- File: `{c.file}`, changed lines: {c.changed_lines}, "
                f"truth lines: {c.truth_lines}",
                "",
                "Developer's fix message:",
                "```text",
                (build / "message.txt").read_text(encoding="utf-8").strip()[:800],
                "```",
                "",
                "What the reviewer sees (fixed → buggy), truth marked:",
                "```diff",
                numbered(diff, set(c.truth_lines)),
                "```",
                "",
                "The real fix (buggy → fixed):",
                "```diff",
                (build / "fix.diff").read_text(encoding="utf-8").strip(),
                "```",
            ]
        else:
            lines += [
                f"- Project: {c.project}, matched to `{c.paired_bug}`",
                f"- Commit: {c.repo_url}/commit/{c.head_sha}",
                f"- File: `{c.file}`, changed lines: {c.changed_lines}",
                "",
                "Commit message:",
                "```text",
                (build / "message.txt").read_text(encoding="utf-8").strip()[:800],
                "```",
                "",
                "What the reviewer sees:",
                "```diff",
                numbered(diff, set()),
                "```",
            ]
        lines.append("")
    out = DATA / "build" / "REVIEW_SAMPLES.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
