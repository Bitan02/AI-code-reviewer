import asyncio

import pytest

from reviewbot.retry import (
    RetryPolicy,
    backoff_delay,
    parse_duration,
    retry_after_from,
    with_retries,
)


class Flaky(Exception):
    def __init__(self, retryable: bool = True, after: float | None = None) -> None:
        self.retryable = retryable
        self.after = after


def run(fn, policy: RetryPolicy, sleeps: list[float]):  # type: ignore[no-untyped-def]
    async def fake_sleep(d: float) -> None:
        sleeps.append(d)

    return asyncio.run(with_retries(
        fn, policy,
        is_retryable=lambda e: isinstance(e, Flaky) and e.retryable,
        retry_after=lambda e: e.after if isinstance(e, Flaky) else None,
        sleep=fake_sleep,
    ))


def test_parse_duration() -> None:
    assert parse_duration("2.295s") == pytest.approx(2.295)
    assert parse_duration("1m30.5s") == pytest.approx(90.5)
    assert parse_duration("1h2m") == pytest.approx(3720)
    assert parse_duration("860ms") == pytest.approx(0.86)
    assert parse_duration("soon") is None


def test_retry_after_sources() -> None:
    groq = '{"error":{"message":"Rate limit reached ... Please try again in 6.2475s. Need'
    gemini = '{"error":{"details":[{"@type":"...RetryInfo","retryDelay":"13s"}]}}'
    assert retry_after_from({}, groq) == pytest.approx(6.2475)
    assert retry_after_from({}, gemini) == pytest.approx(13)
    assert retry_after_from({"retry-after": "4"}, groq) == 4
    assert retry_after_from({}, "Please try again in 860ms.") == pytest.approx(0.86)
    assert retry_after_from({}, "server error") is None


def test_backoff_grows_and_respects_server_wait() -> None:
    p = RetryPolicy(base_delay=1, max_delay=60, jitter=0)
    assert [backoff_delay(a, p, None) for a in (1, 2, 3)] == [1, 2, 4]
    assert backoff_delay(1, p, 9.0) == 9.0  # server asked for longer: obey
    assert backoff_delay(10, p, None) == 60  # capped


def test_retries_then_succeeds() -> None:
    calls = {"n": 0}

    async def fn() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise Flaky()
        return "ok"

    sleeps: list[float] = []
    assert run(fn, RetryPolicy(base_delay=1, jitter=0), sleeps) == "ok"
    assert sleeps == [1, 2]


def test_non_retryable_fails_immediately() -> None:
    async def fn() -> str:
        raise Flaky(retryable=False)

    sleeps: list[float] = []
    with pytest.raises(Flaky):
        run(fn, RetryPolicy(), sleeps)
    assert sleeps == []


def test_gives_up_after_max_attempts() -> None:
    async def fn() -> str:
        raise Flaky()

    sleeps: list[float] = []
    with pytest.raises(Flaky):
        run(fn, RetryPolicy(max_attempts=3, jitter=0), sleeps)
    assert len(sleeps) == 2


def test_long_server_wait_is_not_waited_out() -> None:
    async def fn() -> str:
        raise Flaky(after=3 * 3600)  # e.g. daily quota

    sleeps: list[float] = []
    with pytest.raises(Flaky):
        run(fn, RetryPolicy(max_delay=60), sleeps)
    assert sleeps == []
