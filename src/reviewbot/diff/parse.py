"""Parse a unified diff (git format) into files, hunks and numbered lines.

Why our own parser: the core job of the whole system is "tie a finding to an exact line".
Line numbers come from here, so this code must be small enough to read and test fully.
"""

from __future__ import annotations

import re

from reviewbot.models import DiffLine, FileDiff, Hunk

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_GIT_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


class DiffParseError(ValueError):
    pass


def _strip_prefix(path: str) -> str | None:
    path = path.strip().split("\t")[0]  # some tools append a timestamp after a tab
    if path == "/dev/null":
        return None
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def normalize_path(path: str) -> str:
    """Normalize a path the model wrote, so 'b/src/x.py' and './src/x.py' match 'src/x.py'."""
    p = path.strip().strip("`").replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return p


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    old_no = new_no = 0
    old_left = new_left = 0

    def finish_file() -> None:
        nonlocal current, hunk
        if current is not None:
            files.append(current)
        current, hunk = None, None

    for raw in text.splitlines():
        # Inside a hunk, lines are consumed by counts from the @@ header. This matters:
        # a removed line whose content starts with "-- " would otherwise look like a header.
        if hunk is not None and (old_left > 0 or new_left > 0):
            if raw.startswith("\\"):  # "\ No newline at end of file"
                continue
            tag, content = (raw[:1], raw[1:]) if raw else (" ", "")
            if tag == "+":
                hunk.lines.append(DiffLine(kind="add", content=content, old_line=None,
                                           new_line=new_no))
                new_no += 1
                new_left -= 1
            elif tag == "-":
                hunk.lines.append(DiffLine(kind="del", content=content, old_line=old_no,
                                           new_line=None))
                old_no += 1
                old_left -= 1
            elif tag == " ":
                hunk.lines.append(DiffLine(kind="context", content=content, old_line=old_no,
                                           new_line=new_no))
                old_no += 1
                new_no += 1
                old_left -= 1
                new_left -= 1
            else:
                raise DiffParseError(f"unexpected line inside hunk: {raw[:80]!r}")
            continue
        if raw.startswith("\\"):
            continue

        if m := _GIT_HEADER_RE.match(raw):
            finish_file()
            current = FileDiff(old_path=m.group(1), new_path=m.group(2), status="modified")
            continue
        if raw.startswith("--- ") and (hunk is None or (old_left <= 0 and new_left <= 0)):
            if current is None or current.hunks:  # plain diff without "diff --git" header
                finish_file()
                current = FileDiff(old_path=None, new_path=None, status="modified")
            current.old_path = _strip_prefix(raw[4:])
            continue
        if raw.startswith("+++ ") and current is not None and not current.hunks:
            current.new_path = _strip_prefix(raw[4:])
            if current.old_path is None:
                current.status = "added"
            elif current.new_path is None:
                current.status = "deleted"
            elif current.old_path != current.new_path:
                current.status = "renamed"
            continue
        if current is not None and not current.hunks:
            if raw.startswith("new file mode"):
                current.status = "added"
                current.old_path = None
                continue
            if raw.startswith("deleted file mode"):
                current.status = "deleted"
                current.new_path = None
                continue
            if raw.startswith(("rename from", "rename to", "similarity index")):
                current.status = "renamed"
                continue
            if raw.startswith("Binary files") or raw.startswith("GIT binary patch"):
                current.is_binary = True
                continue
        if m := _HUNK_RE.match(raw):
            if current is None:
                raise DiffParseError("hunk header before any file header")
            old_start, new_start = int(m.group(1)), int(m.group(3))
            old_len = int(m.group(2)) if m.group(2) is not None else 1
            new_len = int(m.group(4)) if m.group(4) is not None else 1
            hunk = Hunk(old_start=old_start, old_len=old_len, new_start=new_start,
                        new_len=new_len, section=m.group(5).strip(), lines=[])
            current.hunks.append(hunk)
            old_no, new_no = old_start, new_start
            old_left, new_left = old_len, new_len
            continue
        # Anything else (index lines, mode lines, commit text) is metadata we don't need.

    finish_file()
    return files
