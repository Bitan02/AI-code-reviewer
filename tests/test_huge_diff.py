"""Huge diffs: reviewed in pieces, never silently truncated; limits are reported."""

import asyncio
import json

from reviewbot.config import ReviewConfig
from reviewbot.diff.parse import parse_diff
from reviewbot.llm.budget import BudgetTracker, Price
from reviewbot.llm.fake import FakeLLM
from reviewbot.pipeline.runner import Deps, run_review


def huge_diff(n_files: int = 60, lines_per_file: int = 40, monster_lines: int = 5000) -> str:
    parts = []
    for i in range(n_files):
        body = "".join(f"+x_{j} = helper_{i}({j})\n" for j in range(lines_per_file))
        parts.append(f"diff --git a/pkg/m{i}.py b/pkg/m{i}.py\n--- a/pkg/m{i}.py\n"
                     f"+++ b/pkg/m{i}.py\n@@ -0,0 +1,{lines_per_file} @@\n{body}")
    body = "".join(f"+y_{j} = big_function({j})  # generated\n" for j in range(monster_lines))
    parts.append(f"diff --git a/pkg/big.py b/pkg/big.py\n--- a/pkg/big.py\n"
                 f"+++ b/pkg/big.py\n@@ -0,0 +1,{monster_lines} @@\n{body}")
    return "".join(parts)


def responder(schema: str, system: str, user: str) -> str:
    if schema == "IntentSummary":
        return json.dumps({"summary": "big", "change_type": "other", "risky_areas": []})
    return json.dumps({"findings": []})


def review(diff: str, cfg: ReviewConfig, responder=responder):  # type: ignore[no-untyped-def]
    fake = FakeLLM(responder)
    deps = Deps(client=fake, budget=BudgetTracker(Price(0, 0), cap_usd=1.0))
    return asyncio.run(run_review(diff, deps, config=cfg)), fake


def test_every_added_line_is_reviewed() -> None:
    diff = huge_diff()
    result, fake = review(diff, ReviewConfig(max_units=1000))
    assert result.coverage.complete
    units = result.coverage.units_total
    assert units > 20
    assert len(fake.calls) == 1 + 4 * units
    # Every added line number of big.py appears in some specialist prompt.
    seen = "\n".join(c["user"] for c in fake.calls[1:])
    for n in (1, 2500, 5000):
        assert f"{n:>6} + y_{n - 1} = big_function" in seen
    added = sum(1 for f in parse_diff(diff) for h in f.hunks for ln in h.lines
                if ln.kind == "add")
    assert added == 60 * 40 + 5000


def test_understand_uses_partial_diff_and_says_so() -> None:
    result, _ = review(huge_diff(), ReviewConfig(max_units=1000))
    assert result.coverage.intent_from_partial_diff


def test_unit_limit_lists_what_was_not_reviewed() -> None:
    result, fake = review(huge_diff(), ReviewConfig(max_units=5))
    cov = result.coverage
    assert not cov.complete
    assert len(fake.calls) == 1 + 4 * 5
    skipped = [f for f in cov.failures if f.stage == "guard"]
    assert len(skipped) == cov.units_total - 5
    assert all("limit is 5" in f.error and f.files for f in skipped)


def test_run_deadline_reports_unstarted_passes() -> None:
    import time

    def slow(schema: str, system: str, user: str) -> str:
        time.sleep(0.05)  # blocks the loop: deterministic for the test
        return responder(schema, system, user)

    cfg = ReviewConfig(max_units=1000, run_deadline_s=0.3, max_concurrency=1)
    result, _ = review(huge_diff(n_files=30, monster_lines=0), cfg, slow)
    cov = result.coverage
    assert not cov.complete
    assert cov.passes_ok < cov.passes_total
    assert any("run deadline" in f.error for f in cov.failures)
    assert cov.passes_ok + len(cov.failures) == cov.passes_total
