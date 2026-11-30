"""Plan stage: split a parsed diff into review units that each fit a token budget.

Rules, in order:
1. Binary and deleted files can't get inline comments on the new side -> skipped, and listed
   in the result as "not reviewed" (never silently dropped).
2. Whole files are packed together greedily into one unit while they fit. Small files share a
   unit, which keeps the number of LLM calls (and cost) down.
3. A file that doesn't fit on its own is split at hunk boundaries.
4. A single hunk that doesn't fit is split into line windows that overlap by a few lines, so
   a bug that straddles a split point is still seen whole in at least one window.
Every diff line ends up in at least one unit; a test checks that.
"""

from __future__ import annotations

from collections.abc import Callable

from reviewbot.diff.render import estimate_tokens, render_item
from reviewbot.models import (
    DiffLine,
    FileDiff,
    Hunk,
    ReviewPlan,
    ReviewUnit,
    SkippedFile,
    UnitItem,
)

# Given a file path, return the *new* version of the file as lines, or None if unavailable.
SourceProvider = Callable[[str], list[str] | None]

WINDOW_OVERLAP = 5


def _split_hunk(hunk: Hunk, max_lines: int) -> list[Hunk]:
    if len(hunk.lines) <= max_lines:
        return [hunk]
    step = max(1, max_lines - WINDOW_OVERLAP)
    pieces: list[Hunk] = []
    start = 0
    while start < len(hunk.lines):
        window = hunk.lines[start : start + max_lines]
        old_nums = [ln.old_line for ln in window if ln.old_line is not None]
        new_nums = [ln.new_line for ln in window if ln.new_line is not None]
        pieces.append(
            Hunk(
                old_start=old_nums[0] if old_nums else hunk.old_start,
                old_len=len(old_nums),
                new_start=new_nums[0] if new_nums else hunk.new_start,
                new_len=len(new_nums),
                section=hunk.section,
                lines=window,
            )
        )
        if start + max_lines >= len(hunk.lines):
            break
        start += step
    return pieces


def _with_context(item: UnitItem, source: SourceProvider | None, n: int) -> UnitItem:
    """Add up to n source lines before the first hunk and after the last hunk."""
    if source is None or n <= 0 or not item.hunks:
        return item
    lines = source(item.file_path)
    if not lines:
        return item
    first = item.hunks[0].new_start
    last_hunk = item.hunks[-1]
    last = last_hunk.new_start + last_hunk.new_len - 1
    before = [
        DiffLine(kind="context", content=lines[i - 1], old_line=None, new_line=i)
        for i in range(max(1, first - n), first)
        if i <= len(lines)
    ]
    after = [
        DiffLine(kind="context", content=lines[i - 1], old_line=None, new_line=i)
        for i in range(last + 1, min(len(lines), last + n) + 1)
    ]
    return item.model_copy(update={"context_before": before, "context_after": after})


def _item_tokens(item: UnitItem) -> int:
    return estimate_tokens(render_item(item))


def plan_review(
    files: list[FileDiff],
    *,
    unit_token_budget: int = 3000,
    source: SourceProvider | None = None,
    context_lines: int = 5,
) -> ReviewPlan:
    skipped: list[SkippedFile] = []
    items: list[UnitItem] = []

    # Rough line budget for splitting a single hunk: assume ~90 chars/line incl. numbering.
    max_lines_per_window = max(20, unit_token_budget * 3 // 90)

    for f in files:
        if f.is_binary:
            skipped.append(SkippedFile(path=f.path, reason="binary file"))
            continue
        if f.status == "deleted":
            skipped.append(SkippedFile(path=f.path, reason="file deleted"))
            continue
        if not f.hunks:
            skipped.append(SkippedFile(path=f.path, reason="no content changes (rename/mode)"))
            continue

        whole = _with_context(
            UnitItem(file_path=f.path, status=f.status, hunks=f.hunks), source, context_lines
        )
        if _item_tokens(whole) <= unit_token_budget:
            items.append(whole)
            continue

        # Too big: split into groups of hunks (and windows of huge hunks).
        pieces = [p for h in f.hunks for p in _split_hunk(h, max_lines_per_window)]
        groups: list[list[Hunk]] = [[]]
        for p in pieces:
            trial = UnitItem(file_path=f.path, status=f.status, hunks=[*groups[-1], p])
            if groups[-1] and _item_tokens(trial) > unit_token_budget:
                groups.append([p])
            else:
                groups[-1].append(p)
        for idx, g in enumerate(groups, start=1):
            items.append(
                _with_context(
                    UnitItem(file_path=f.path, status=f.status, hunks=g, part=idx,
                             parts=len(groups)),
                    source,
                    context_lines,
                )
            )

    # Greedy packing of items into units.
    units: list[ReviewUnit] = []
    current: list[UnitItem] = []
    current_tokens = 0
    for item in items:
        t = _item_tokens(item)
        if current and current_tokens + t > unit_token_budget:
            units.append(_make_unit(len(units) + 1, current, current_tokens))
            current, current_tokens = [], 0
        current.append(item)
        current_tokens += t
    if current:
        units.append(_make_unit(len(units) + 1, current, current_tokens))

    return ReviewPlan(files=files, units=units, skipped=skipped)


def _make_unit(n: int, items: list[UnitItem], tokens: int) -> ReviewUnit:
    return ReviewUnit(id=f"u{n}", items=items, est_tokens=tokens)
