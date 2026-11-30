"""Turn review units into the text the model sees.

Key idea: every line the model may comment on carries its *new-file line number* printed in
front. Models are bad at counting lines from an "@@ -10,7 +12,9 @@" header, but very good at
copying a number that is written next to the code. Removed lines get no number (there is
nothing on the new side to comment on), and extra context lines from the source file are
marked with "~" because GitHub cannot comment on lines outside the diff.
"""

from __future__ import annotations

from reviewbot.models import DiffLine, ReviewUnit, UnitItem

_MARK = {"add": "+", "del": "-", "context": " "}


def _render_line(ln: DiffLine, *, extra: bool = False) -> str:
    if extra:
        return f"{ln.new_line:>6} ~ {ln.content}"
    num = f"{ln.new_line:>6}" if ln.new_line is not None else " " * 6
    return f"{num} {_MARK[ln.kind]} {ln.content}"


def render_item(item: UnitItem) -> str:
    part = f" [part {item.part}/{item.parts}]" if item.parts > 1 else ""
    out = [f"### File: {item.file_path} ({item.status}){part}"]
    if item.context_before:
        out.append("  (surrounding code, not changed)")
        out.extend(_render_line(ln, extra=True) for ln in item.context_before)
    for h in item.hunks:
        header = f"@@ -{h.old_start},{h.old_len} +{h.new_start},{h.new_len} @@"
        out.append(f"{header} {h.section}".rstrip())
        out.extend(_render_line(ln) for ln in h.lines)
    if item.context_after:
        out.append("  (surrounding code, not changed)")
        out.extend(_render_line(ln, extra=True) for ln in item.context_after)
    return "\n".join(out)


def render_unit(unit: ReviewUnit) -> str:
    return "\n\n".join(render_item(i) for i in unit.items)


def estimate_tokens(text: str) -> int:
    """Rough token count: ~3 characters per token for code.

    Deliberately pessimistic (English prose is ~4 chars/token): it's used for chunking and
    for worst-case budget checks, where over-estimating is the safe direction. Real token
    counts always come from the API's usage report.
    """
    return len(text) // 3 + 1
