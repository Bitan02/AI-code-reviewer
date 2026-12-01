"""Retry with exponential backoff, jitter and server-supplied Retry-After.

Used for every external call (LLM APIs and the GitHub API).

Rules:
- Only retry errors marked retryable (429 rate limit, 5xx, timeouts, network errors).
  A 400 "bad request" will fail the same way every time, so retrying it only wastes time.
- Wait max(backoff, what the server asked for). The server knows its own limits better than
  our backoff formula does.
- If the server asks us to wait longer than `max_delay` (e.g. a daily quota resets in 3 h),
  give up now instead of hanging the review.
- Jitter (a random part of the wait) stops many tasks that failed together from all retrying
  at the same instant and failing together again.
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 60.0
    jitter: float = 0.25  # +/- 25 %


class RetryableError(Exception):
    """Base for errors that carry retry information."""

    retryable: bool = False
    retry_after: float | None = None


def backoff_delay(attempt: int, policy: RetryPolicy, retry_after: float | None,
                  rand: Callable[[], float] = random.random) -> float:
    """Delay before retry number `attempt` (1 = first retry)."""
    exp = policy.base_delay * float(2 ** (attempt - 1))
    jittered = exp * (1 + policy.jitter * (2 * rand() - 1))
    return min(policy.max_delay, max(jittered, retry_after or 0.0))


_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNIT = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def parse_duration(text: str) -> float | None:
    """'2.295s' -> 2.295, '1m30.5s' -> 90.5, '860ms' -> 0.86, '1h2m' -> 3720."""
    text = text.strip()
    parts = list(_PART.finditer(text))
    if not parts or "".join(m.group(0) for m in parts) != text:
        return None
    return sum(float(m.group(1)) * _UNIT[m.group(2)] for m in parts)


# "ms" first so "860ms" isn't read as 860 minutes; the match stops before any trailing ".".
_TRY_AGAIN = re.compile(r"try again in ((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", re.IGNORECASE)
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"([0-9.]+s)"')


def retry_after_from(headers: dict[str, str], body: str) -> float | None:
    """Find how long the server wants us to wait, from headers or the error body."""
    for key in ("retry-after", "Retry-After"):
        if key in headers:
            try:
                return float(headers[key])
            except ValueError:
                pass
    for pattern in (_TRY_AGAIN, _RETRY_DELAY):  # Groq message, Gemini RetryInfo
        if m := pattern.search(body):
            return parse_duration(m.group(1))
    return None


async def with_retries(
    fn: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    *,
    is_retryable: Callable[[BaseException], bool],
    retry_after: Callable[[BaseException], float | None] = lambda e: None,
    on_retry: Callable[[int, float, BaseException], None] = lambda a, d, e: None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    attempt = 1
    while True:
        try:
            return await fn()
        except Exception as e:
            if not is_retryable(e) or attempt >= policy.max_attempts:
                raise
            wanted = retry_after(e)
            if wanted is not None and wanted > policy.max_delay:
                raise  # e.g. daily quota: waiting is pointless
            delay = backoff_delay(attempt, policy, wanted)
            on_retry(attempt, delay, e)
            await sleep(delay)
            attempt += 1
