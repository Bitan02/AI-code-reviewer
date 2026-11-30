"""Benchmark dataset: case model, ground truth, and the selection filters.

Everything here is a pure function (no git, no network) so it can be unit-tested. The git
work lives in benchmark/build_dataset.py.

Terminology for a benchmark case = one "pull request" the reviewer sees:
- base: the code before the PR.  head: the code after the PR.
- bug case:   base = developer's FIXED commit, head = BUGGY commit.
              The PR therefore *introduces* the real bug.
- clean case: base = parent commit, head = an ordinary commit with no known bug.
"""

from __future__ import annotations

import ast
import re
import warnings
from typing import Literal

from pydantic import BaseModel

from reviewbot.diff.parse import parse_diff


class BenchCase(BaseModel):
    id: str
    kind: Literal["bug", "clean"]
    project: str
    repo_url: str
    base_sha: str
    head_sha: str
    file: str  # the single source file the PR changes
    changed_lines: int  # added + removed lines in the PR diff
    truth_lines: list[int]  # head-side lines where the bug is (bug cases only)
    bugsinpy_id: int | None = None
    buggy_is_parent_of_fixed: bool | None = None  # sanity info for bug cases
    paired_bug: str | None = None  # clean cases: the bug case it was matched to


# ---------------------------------------------------------------- selection filters

TEST_PATH = re.compile(r"(^|/)(tests?|testing)(/|$)|(^|/)test_[^/]*\.py$|_test\.py$|conftest\.py$")

FIX_LIKE = re.compile(
    r"\b(fix(e[sd]|ing)?|bugs?|errors?|issues?|regress\w*|revert\w*|crash\w*|broken|wrong|"
    r"incorrect|hotfix|typos?|patch(ed)?|fail\w*|mistake|oops|workaround|"
    # added after the first sample check: "so it won't break when ..." was a hidden fix
    r"break\w*|broke|prevent\w*|avoid\w*|handl\w*|properly|correct(ly|ion|s|ed)?|"
    r"should|closes?\s+#\d+|resolves?\s+#\d+)\b",
    re.IGNORECASE,
)

# Release / version-bump commits: real code, but nobody reviews them for bugs.
RELEASE_LIKE = re.compile(r"\b(release[sd]?|bump(ed|s)?|version)\b|:bookmark:|^v?\d+\.\d+",
                          re.IGNORECASE | re.MULTILINE)
VERSION_LINE = re.compile(
    r"^\s*(__version__|__version_info__|VERSION|version|version_info)\s*=", re.IGNORECASE)

MIN_CHANGED, MAX_CHANGED = 1, 12


def is_source_py(path: str) -> bool:
    return path.endswith(".py") and not TEST_PATH.search(path)


def looks_like_fix(message: str) -> bool:
    return bool(FIX_LIKE.search(message))


def looks_like_release(message: str, diff_text: str) -> bool:
    """A release commit, or a diff whose only code changes are version assignments."""
    if RELEASE_LIKE.search(message):
        return True
    changed = [ln.content for f in parse_diff(diff_text) for h in f.hunks for ln in h.lines
               if ln.kind != "context" and ln.content.strip()]
    return bool(changed) and all(VERSION_LINE.match(c) for c in changed)


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                node.body = body[1:] or [ast.Pass()]
    return tree


def code_changed(before: str, after: str) -> bool | None:
    """Does the *code* differ, ignoring comments, docstrings and formatting?

    Uses Python's own parser: comments never reach the syntax tree, and we drop docstrings,
    so a docstring- or comment-only commit compares equal. `ast.parse` only parses; it never
    runs the code. Returns None if either version doesn't parse (e.g. Python 2 syntax): the
    caller then rejects the candidate, the conservative choice.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            a = _strip_docstrings(ast.parse(before))
            b = _strip_docstrings(ast.parse(after))
    except (SyntaxError, ValueError):
        return None
    return ast.dump(a, include_attributes=False) != ast.dump(b, include_attributes=False)


def count_changed(diff_text: str) -> int:
    return sum(1 for f in parse_diff(diff_text) for h in f.hunks for ln in h.lines
               if ln.kind != "context")


def has_code_change(diff_text: str) -> bool:
    """True if at least one changed line is more than a blank line or a comment.

    Comment-only clean diffs would be trivially bug-free and make false-alarm numbers look
    better than they are, so we exclude them.
    """
    for f in parse_diff(diff_text):
        for h in f.hunks:
            for ln in h.lines:
                s = ln.content.strip()
                if ln.kind != "context" and s and not s.startswith(("#", '"""', "'''")):
                    return True
    return False


# ---------------------------------------------------------------- ground truth


def truth_lines(pr_diff: str) -> list[int]:
    """Head-side line numbers where the bug is, from the bug-introducing diff.

    The diff goes fixed -> buggy, so:
    - lines the fix *replaced* appear as added ("+") lines: those are the bug;
    - if the fix only *added* code (e.g. a missing check), the bug-introducing diff only
      deletes it. Nothing on the head side changed, so the truth is the context line just
      before and just after the deletion, where a reviewer would comment
      ("a check was removed here").
    """
    truth: set[int] = set()
    for f in parse_diff(pr_diff):
        for h in f.hunks:
            lines = h.lines
            i = 0
            while i < len(lines):
                if lines[i].kind == "context":
                    i += 1
                    continue
                j = i
                while j < len(lines) and lines[j].kind != "context":
                    j += 1
                block = lines[i:j]  # a run of consecutive changed lines
                adds = [ln.new_line for ln in block if ln.kind == "add" and ln.new_line]
                if adds:
                    truth.update(adds)
                else:
                    before = lines[i - 1].new_line if i > 0 else None
                    after = lines[j].new_line if j < len(lines) else None
                    truth.update(n for n in (before, after) if n is not None)
                i = j
    return sorted(truth)
