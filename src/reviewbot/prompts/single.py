"""Ablation baseline prompt: one reviewer, all categories, one call per unit.

Built from the *same* category checklists and reporting rules as the specialists, so the
benchmark compares the pipeline design (understand + 4 focused passes) against a single
pass, not better prompts against worse prompts.
"""

from __future__ import annotations

from reviewbot.models import Category
from reviewbot.prompts import UNTRUSTED_RULES, wrap_untrusted
from reviewbot.prompts.specialists import COMMON, FOCUS

_CHECKLISTS = "\n\n".join(
    f"[{c.value}]\n" + FOCUS[c].replace("You review ONLY for", "Look for") for c in Category
)

SYSTEM = (
    "You are an expert code reviewer. Review the diff for problems in these four categories "
    "and set `category` on each finding to one of: "
    + ", ".join(c.value for c in Category)
    + f".\n\n{_CHECKLISTS}\n\n{COMMON}\n\n{UNTRUSTED_RULES}\n\n"
    "Answer with JSON matching the given schema."
)


def build_user(*, unit_text: str, nonce: str) -> str:
    return f"The diff to review:\n{wrap_untrusted('DIFF', unit_text, nonce)}"
