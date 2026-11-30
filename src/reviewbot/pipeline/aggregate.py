"""Stage 5: turn raw specialist findings into the final, short list of comments.

This is a pure function (no LLM, no I/O). That has two benefits:
- It's fully unit-testable.
- The benchmark can re-run it offline on saved raw findings with different settings, e.g.
  confidence threshold 0 for the "no filter" ablation, at zero extra LLM cost.

Steps, in order:
1. Location check: the file must be in the diff and the line must be one GitHub can comment
   on. A finding pointing at a line that isn't there is almost always a hallucination.
2. Deduplicate: two specialists often flag the same spot. Keep the most confident one.
3. Confidence threshold: drop guesses.
4. Cap: keep the N most severe (then most confident). A review with 40 comments gets ignored.
Everything removed is kept in `dropped` with a reason, so nothing disappears silently.
"""

from __future__ import annotations

import re

from reviewbot.diff.parse import normalize_path
from reviewbot.models import SEVERITY_RANK, DroppedFinding, Finding

NEAR_LINES = 2
SIMILARITY = 0.5

_WORD = re.compile(r"[a-z0-9_]+")


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 2}


def _similar(a: Finding, b: Finding) -> bool:
    wa, wb = _words(a.title + " " + a.explanation), _words(b.title + " " + b.explanation)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= SIMILARITY


def _is_duplicate(f: Finding, kept: list[Finding]) -> bool:
    for k in kept:
        if k.file != f.file or abs(k.line - f.line) > NEAR_LINES:
            continue
        # One comment per line: GitHub shows comments on the same line as one thread, and
        # live runs showed different specialists describing the same bug in different words
        # (which word overlap can't catch). The kept one is the most confident.
        if k.line == f.line:
            return True
        # Nearby lines: same category, or different categories saying the same thing.
        if k.category == f.category or _similar(k, f):
            return True
    return False


def aggregate(
    raw: list[Finding],
    commentable: dict[str, set[int]],
    *,
    threshold: float,
    max_comments: int,
) -> tuple[list[Finding], list[DroppedFinding]]:
    dropped: list[DroppedFinding] = []

    located: list[Finding] = []
    for f in raw:
        path = normalize_path(f.file)
        if path in commentable and f.line in commentable[path]:
            located.append(f.model_copy(update={"file": path}))
        else:
            dropped.append(DroppedFinding(finding=f, reason="invalid_location"))

    unique: list[Finding] = []
    for f in sorted(located, key=lambda x: (-x.confidence, SEVERITY_RANK[x.severity])):
        if _is_duplicate(f, unique):
            dropped.append(DroppedFinding(finding=f, reason="duplicate"))
        else:
            unique.append(f)

    confident: list[Finding] = []
    for f in unique:
        if f.confidence < threshold:
            dropped.append(DroppedFinding(finding=f, reason="low_confidence"))
        else:
            confident.append(f)

    ranked = sorted(confident, key=lambda x: (SEVERITY_RANK[x.severity], -x.confidence))
    kept = ranked[:max_comments]
    dropped.extend(DroppedFinding(finding=f, reason="over_cap") for f in ranked[max_comments:])

    kept.sort(key=lambda x: (x.file, x.line))
    return kept, dropped
