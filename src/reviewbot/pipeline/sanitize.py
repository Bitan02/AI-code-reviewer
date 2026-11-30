"""Prompt-injection defence, layer 3: clean model output before anyone sees it.

Model output is influenced by untrusted input, so it is untrusted too. Before findings are
shown or posted as GitHub comments:
- "<!--" is escaped, so model text can't forge ReviewBot's hidden idempotency marker or hide
  content in an HTML comment.
- "@name" mentions are broken with a zero-width space, so an injected diff can't make the bot
  ping (spam) arbitrary GitHub users.
- Control characters are removed and lengths are capped.
"""

from __future__ import annotations

import re

from reviewbot.models import Finding

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MENTION = re.compile(r"(?<![\w`])@(?=[A-Za-z0-9])")

LIMITS = {"title": 200, "explanation": 1500, "suggested_fix": 1500}


def clean_text(text: str, limit: int) -> str:
    text = _CONTROL.sub("", text)
    text = text.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
    text = _MENTION.sub("@​", text)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def sanitize_finding(f: Finding) -> Finding:
    return f.model_copy(update={k: clean_text(getattr(f, k), n) for k, n in LIMITS.items()})
