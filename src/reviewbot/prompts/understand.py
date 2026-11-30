"""Stage 3 prompt: summarise what the change is trying to do.

Why a separate "understand" stage: specialists review one chunk at a time. Without a summary
of the whole PR, a chunk-level reviewer can't tell "this deleted check was moved elsewhere"
from "this deleted check is a bug". One cheap call gives every specialist that big picture.
"""

from __future__ import annotations

from reviewbot.prompts import UNTRUSTED_RULES, wrap_untrusted

SYSTEM = f"""\
You are a senior software engineer reading a pull request before reviewing it.
Summarise the intent of the change: what it does and why, based only on the data given.
Do not review or criticise yet. Be factual and brief.

{UNTRUSTED_RULES}

Answer with JSON matching the given schema."""


def build_user(*, title: str, body: str, file_overview: str, diff_text: str,
               partial: bool, nonce: str) -> str:
    note = (
        "NOTE: the diff below is only the first part of a larger change; the file overview "
        "lists every file.\n\n"
        if partial
        else ""
    )
    pr_meta = f"Title: {title or '(none)'}\nDescription:\n{body or '(none)'}"
    return (
        f"{wrap_untrusted('PR_METADATA', pr_meta, nonce)}\n\n"
        f"Files changed:\n{wrap_untrusted('FILE_LIST', file_overview, nonce)}\n\n"
        f"{note}{wrap_untrusted('DIFF', diff_text, nonce)}"
    )
