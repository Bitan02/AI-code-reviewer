"""LLM judge: does a reviewer comment describe the *actual* bug?

Why a judge at all: "a finding within ±3 lines" is not enough. A comment like "add a test
here" on the right line would count as catching the bug. The judge checks the explanation
against what the developer actually fixed.

Design choices:
- A different model family from the reviewer (Gemini judging Groq/gpt-oss), to reduce the
  risk that the judge favours text in its own style.
- The judge sees the developer's real fix and commit message: ground truth, not opinion.
- Binary output (matches yes/no) with a short reason: easier to validate against human
  labels than a 1-10 score.
- The fix diff, message and finding are all untrusted text, wrapped like everywhere else.
- Validated against human labels on 20 cases before any detection number is trusted.
- v2 (2026-12-02): the prompt now says the reviewer saw the *bug-introducing* change, i.e.
  the fix reversed. v1 didn't, so it rejected correct comments like "this PR removes X"
  (when the fix adds X back) as "backwards". v1 verdicts are kept in
  benchmark/results/judgments_v1.jsonl; see docs/WHAT_BROKE.md.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from reviewbot.models import Finding
from reviewbot.prompts import UNTRUSTED_RULES, wrap_untrusted

JUDGE_PROMPT_VERSION = "v2"


class JudgeVerdict(BaseModel):
    reasoning: str = Field(description="One or two sentences, written before deciding.")
    matches: bool = Field(description="True only if the comment identifies the real bug.")


SYSTEM = f"""\
You are grading an automated code reviewer against known ground truth.

How the benchmark works (read carefully, it decides the direction of everything):
- The reviewer was shown a pull request that INTRODUCES the bug: the change from the fixed
  code to the buggy code. That is the developer's fix *reversed*.
- So if the fix ADDS a line, the reviewer saw a PR that REMOVES it, and the other way round.
  A comment like "this change removes X, which breaks Y" is the correct reading when the
  fix adds X back. Never mark a comment wrong for describing the change in that direction.

You get:
1. The REAL BUG: the developer's fix (a diff from the buggy code to the fixed code) and the
   fix's commit message.
2. ONE COMMENT the reviewer left on the bug-introducing pull request, near the location of
   the fix.

Decide whether the comment identifies the same defect the fix addresses: a developer reading
the comment would be led to the actual bug. It does not need to propose the identical fix.

matches = false when the comment:
- is about a different problem than the one fixed,
- is generic ("add tests", "add error handling", "validate input") without naming the
  specific defect,
- only describes what the code does, or is about style.

Write your reasoning first, then decide. Be strict: when in doubt, matches = false.

{UNTRUSTED_RULES}

Answer with JSON matching the given schema."""


def build_user(*, fix_diff: str, fix_message: str, finding: Finding, nonce: str) -> str:
    comment = (f"File: {finding.file}, line {finding.line}\n"
               f"Title: {finding.title}\nExplanation: {finding.explanation}\n"
               f"Suggested fix: {finding.suggested_fix}")
    return (
        "REAL BUG — the developer's fix commit message:\n"
        f"{wrap_untrusted('FIX_MESSAGE', fix_message.strip()[:1500], nonce)}\n\n"
        "REAL BUG — the developer's fix (buggy -> fixed):\n"
        f"{wrap_untrusted('FIX_DIFF', fix_diff, nonce)}\n\n"
        "THE REVIEWER'S COMMENT on the bug-introducing PR (fixed -> buggy, i.e. the fix "
        "reversed):\n"
        f"{wrap_untrusted('COMMENT', comment, nonce)}"
    )
