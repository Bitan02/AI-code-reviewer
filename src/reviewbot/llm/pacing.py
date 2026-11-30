"""Client-side rate limiting: stay under the provider's tokens/requests per minute.

Why pace instead of just retrying on 429: a 429 means we already wasted a round trip, and
when several parallel calls hit the limit together they all back off and retry together.
Pacing spaces calls out *before* sending, so 429s become rare. Retries stay as the safety
net, because our token estimate is only an estimate.

Mechanism: a sliding 60-second window. Each call books (time, tokens). A new call waits
until the tokens booked in the last 60 s plus its own fit under the limit. After the call,
the booking is corrected to the real token count from the API.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

WINDOW_S = 60.0


class PacingError(Exception):
    pass


@dataclass
class Booking:
    at: float
    tokens: int


class Pacer:
    def __init__(self, *, tokens_per_minute: int | None, requests_per_minute: int | None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.tpm = tokens_per_minute
        self.rpm = requests_per_minute
        self._clock = clock
        self._sleep = sleep
        self._bookings: deque[Booking] = deque()
        self._lock = asyncio.Lock()  # one waiter at a time, so calls go out in order
        self.total_wait_s = 0.0

    def _prune(self, now: float) -> None:
        while self._bookings and now - self._bookings[0].at >= WINDOW_S:
            self._bookings.popleft()

    def _fits(self, tokens: int) -> bool:
        used = sum(b.tokens for b in self._bookings)
        tpm_ok = self.tpm is None or used + tokens <= self.tpm
        rpm_ok = self.rpm is None or len(self._bookings) + 1 <= self.rpm
        return tpm_ok and rpm_ok

    async def acquire(self, tokens: int) -> Booking:
        if self.tpm is not None and tokens > self.tpm:
            raise PacingError(
                f"one call needs ~{tokens} tokens but the limit is {self.tpm}/min; "
                "lower unit_token_budget or max_output_tokens"
            )
        async with self._lock:
            while True:
                now = self._clock()
                self._prune(now)
                if self._fits(tokens):
                    booking = Booking(now, tokens)
                    self._bookings.append(booking)
                    return booking
                # Wait until the oldest booking leaves the window, then re-check.
                wait = WINDOW_S - (now - self._bookings[0].at) + 0.05
                self.total_wait_s += wait
                await self._sleep(wait)

    def correct(self, booking: Booking, actual_tokens: int) -> None:
        """Replace the estimate with the real count once the API reports it."""
        booking.tokens = actual_tokens


class NoPacer(Pacer):
    def __init__(self) -> None:
        super().__init__(tokens_per_minute=None, requests_per_minute=None)
