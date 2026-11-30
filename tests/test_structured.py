"""The single LLM call path: retries, re-asks, timeouts and budget bookkeeping."""

import asyncio
import json
from typing import Any

import pytest

from reviewbot.llm.budget import BudgetTracker, Price
from reviewbot.llm.client import LLMError, LLMResponse
from reviewbot.llm.structured import CallPolicy, StructuredOutputError, call_structured
from reviewbot.models import IntentSummary
from reviewbot.retry import RetryPolicy

GOOD = json.dumps({"summary": "s", "change_type": "feature", "risky_areas": []})
FAST = CallPolicy(retry=RetryPolicy(max_attempts=3, base_delay=0, jitter=0),
                  max_reasks=1, call_timeout_s=0.2)


class Scripted:
    """Plays back a list of actions: a str answer, an exception, or ("sleep", seconds)."""

    provider = "fake"
    model = "m"

    def __init__(self, actions: list[Any], finish: str = "stop") -> None:
        self.actions = list(actions)
        self.prompts: list[str] = []
        self.finish = finish

    async def generate(self, *, system: str, user: str, schema: dict[str, Any],
                       schema_name: str, max_output_tokens: int) -> LLMResponse:
        self.prompts.append(user)
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        if isinstance(action, tuple):
            await asyncio.sleep(action[1])
            return LLMResponse(GOOD, 10, 10, "m", "stop")
        finish = "length" if action == "CUT" else "stop"
        return LLMResponse(action, 100, 50, "m", finish)


def call(client: Scripted, budget: BudgetTracker | None = None):  # type: ignore[no-untyped-def]
    budget = budget or BudgetTracker(Price(1.0, 1.0), cap_usd=1.0)
    return asyncio.run(call_structured(client, budget, IntentSummary, system="sys",
                                       user="diff", max_output_tokens=100, policy=FAST))


def test_reask_with_validation_error_fixes_output() -> None:
    client = Scripted(['{"summary": "s"}', GOOD])
    r = call(client)
    assert r.value.change_type == "feature"
    assert r.reasks == 1
    assert "YOUR PREVIOUS ANSWER WAS REJECTED" in client.prompts[1]
    assert "change_type" in client.prompts[1]  # the actual error is attached
    assert r.usage.calls == 2  # both calls were paid for and counted


def test_gives_up_after_reasks() -> None:
    client = Scripted(["not json", "still not json"])
    with pytest.raises(StructuredOutputError):
        call(client)


def test_cut_off_output_is_reasked_with_shorter_instructions() -> None:
    client = Scripted(["CUT", GOOD])
    r = call(client)
    assert r.reasks == 1
    assert "at most 5 findings" in client.prompts[1]


def test_rate_limit_is_retried() -> None:
    client = Scripted([LLMError("429", retryable=True, status=429, retry_after=0.0), GOOD])
    r = call(client)
    assert r.attempts == 2 and r.reasks == 0


def test_bad_request_is_not_retried() -> None:
    client = Scripted([LLMError("400", retryable=False, status=400), GOOD])
    with pytest.raises(LLMError):
        call(client)
    assert len(client.prompts) == 1


def test_slow_call_times_out_and_is_retried() -> None:
    client = Scripted([("sleep", 5.0), GOOD])
    r = call(client)
    assert r.attempts == 2


def test_failed_attempts_release_their_budget_reservation() -> None:
    budget = BudgetTracker(Price(1.0, 1.0), cap_usd=1.0)
    client = Scripted([LLMError("503", retryable=True, retry_after=0.0)] * 2 + [GOOD])
    call(client, budget)
    assert budget._reserved_usd == pytest.approx(0.0)
    assert budget.usage.calls == 1  # only the successful call cost money
