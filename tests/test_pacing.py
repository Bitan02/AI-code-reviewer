import asyncio

import pytest

from reviewbot.llm.pacing import Pacer, PacingError


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.now += s


def test_waits_when_tokens_per_minute_would_be_exceeded() -> None:
    clock = FakeClock()
    p = Pacer(tokens_per_minute=8000, requests_per_minute=None, clock=clock,
              sleep=clock.sleep)

    async def scenario() -> None:
        await p.acquire(5000)
        clock.now = 10
        await p.acquire(2000)  # 7000 in window: fits
        assert clock.slept == []
        await p.acquire(2000)  # 9000 > 8000: must wait for the first booking to expire
        assert clock.now >= 60

    asyncio.run(scenario())
    assert p.total_wait_s == pytest.approx(sum(clock.slept))


def test_correction_with_real_usage_frees_room() -> None:
    clock = FakeClock()
    p = Pacer(tokens_per_minute=8000, requests_per_minute=None, clock=clock,
              sleep=clock.sleep)

    async def scenario() -> None:
        b = await p.acquire(6000)
        p.correct(b, 1000)  # the call really used far fewer tokens
        await p.acquire(6000)
        assert clock.slept == []

    asyncio.run(scenario())


def test_requests_per_minute() -> None:
    clock = FakeClock()
    p = Pacer(tokens_per_minute=None, requests_per_minute=2, clock=clock, sleep=clock.sleep)

    async def scenario() -> None:
        for _ in range(3):
            await p.acquire(1)
        assert clock.now >= 60

    asyncio.run(scenario())


def test_single_call_bigger_than_limit_is_refused() -> None:
    p = Pacer(tokens_per_minute=8000, requests_per_minute=None)
    with pytest.raises(PacingError):
        asyncio.run(p.acquire(9000))
