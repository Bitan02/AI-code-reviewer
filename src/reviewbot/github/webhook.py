"""Webhook security and idempotency. Pure functions, used by the webhook server (server.py)
and the PR review service (github/review_pr.py).

Three separate protections:
1. Signature: GitHub signs each delivery with HMAC-SHA256 using a secret only GitHub and we
   know. Without checking it, anyone on the internet could POST a fake "PR opened" event and
   make us spend LLM budget. Compare with `hmac.compare_digest` (constant time) so an
   attacker can't guess the signature byte by byte from response timings.
2. Delivery dedupe: GitHub may deliver the same event more than once (and our redelivery
   sweeper resends failures). Each delivery has a unique X-GitHub-Delivery ID; we remember
   recent IDs and ignore repeats. In-memory only: lost on restart, hence layer 3.
3. Review marker: every review we post contains a hidden marker with the commit SHA. Before
   posting, we check if a review with that marker already exists. This lives in GitHub
   itself, so it survives restarts and works with no database.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections import OrderedDict
from collections.abc import Callable

MARKER_VERSION = "v2"
# v2 adds the review's status. Only a *complete* review marks a commit as done, so an
# incomplete one (rate limit, missing key, outage) never blocks a later retry.
# v1 markers (no status) are ignored on purpose: they were posted even for incomplete runs.
_MARKER_RE = re.compile(
    r"<!-- reviewbot:v2 head_sha=([0-9a-f]{7,64}) status=(complete|partial) -->")


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """True only if `header` is GitHub's valid X-Hub-Signature-256 for this exact body."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    return hmac.compare_digest(sign(secret, body), header)


class DeliveryDeduper:
    """Remembers recent delivery IDs (bounded size, time-limited)."""

    def __init__(self, max_items: int = 5000, ttl_s: float = 24 * 3600,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._max = max_items
        self._ttl = ttl_s
        self._now = clock

    def first_time(self, delivery_id: str) -> bool:
        """True the first time an ID is seen, False for repeats."""
        now = self._now()
        while self._seen:
            oldest_id, at = next(iter(self._seen.items()))
            if now - at < self._ttl and len(self._seen) < self._max:
                break
            self._seen.pop(oldest_id)
        if delivery_id in self._seen:
            return False
        self._seen[delivery_id] = now
        return True


def review_marker(head_sha: str, *, complete: bool = True) -> str:
    if not re.fullmatch(r"[0-9a-f]{7,64}", head_sha):
        raise ValueError("head_sha must be a hex commit SHA")
    status = "complete" if complete else "partial"
    return f"<!-- reviewbot:{MARKER_VERSION} head_sha={head_sha} status={status} -->"


def already_reviewed(head_sha: str, existing_bodies: list[str]) -> bool:
    """Did we already post a *complete* review for this exact commit?

    Model output is sanitized so it can never contain "<!--" (see sanitize.py), so only
    ReviewBot itself can produce a valid marker in a review body.
    """
    return any(m.group(1) == head_sha and m.group(2) == "complete" for body in existing_bodies
               for m in _MARKER_RE.finditer(body))
