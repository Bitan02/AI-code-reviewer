"""One structured LLM call, with every reliability layer in one readable place.

    for each ask (first ask + up to `max_reasks` re-asks):
        with retries (429 / 5xx / timeout / network, honouring Retry-After):
            pacer.acquire          wait until we're under tokens/requests per minute
            budget.reserve         refuse if the worst case would exceed the cap
            client.generate        bounded by a per-attempt timeout
            budget.settle          record the real cost
        validate with Pydantic     -> success: return
        invalid / cut off          -> re-ask, attaching the exact validation error

Why re-ask with the error: the most common failure is a small slip (a missing field, a
confidence of 95 instead of 0.95). Showing the model exactly what was wrong usually fixes it
in one more call. Re-asking blindly gives the same mistake again.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from reviewbot import log
from reviewbot.diff.render import estimate_tokens
from reviewbot.llm.budget import BudgetTracker
from reviewbot.llm.client import LLMClient, LLMError, LLMResponse
from reviewbot.llm.pacing import NoPacer, Pacer
from reviewbot.llm.schema import llm_schema
from reviewbot.models import Usage
from reviewbot.retry import RetryPolicy, with_retries

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class CallPolicy:
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    max_reasks: int = 1
    call_timeout_s: float = 90.0
    # Used only for pacing estimates; corrected with real counts after each call.
    expected_output_tokens: int = 800


class StructuredOutputError(Exception):
    """The model answered, but never with valid data for the expected schema."""

    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


@dataclass
class StructuredResult(Generic[T]):
    value: T
    usage: Usage
    served_model: str
    attempts: int  # HTTP attempts, including retries
    reasks: int


def _reask_suffix(problem: str, raw: str) -> str:
    return (
        "\n\nYOUR PREVIOUS ANSWER WAS REJECTED.\n"
        f"Problem: {problem}\n"
        f"Previous answer (first 1500 chars):\n{raw[:1500]}\n\n"
        "Answer again with ONLY valid JSON that matches the schema exactly. Fix the problem "
        "above; do not change anything else about the task."
    )


async def call_structured(
    client: LLMClient,
    budget: BudgetTracker,
    model_cls: type[T],
    *,
    system: str,
    user: str,
    max_output_tokens: int,
    pacer: Pacer | None = None,
    policy: CallPolicy | None = None,
    log_ctx: dict[str, Any] | None = None,
) -> StructuredResult[T]:
    pacer = pacer or NoPacer()
    policy = policy or CallPolicy()
    ctx = log_ctx or {}
    schema = llm_schema(model_cls)
    total = Usage()
    attempts = 0

    async def one_attempt(prompt: str) -> LLMResponse:
        nonlocal attempts
        attempts += 1
        est_in = estimate_tokens(system + prompt)
        booking = await pacer.acquire(est_in + min(max_output_tokens,
                                                   policy.expected_output_tokens))
        try:
            reservation = budget.reserve(est_in, max_output_tokens)
        except Exception:
            pacer.correct(booking, 0)
            raise
        try:
            resp = await asyncio.wait_for(
                client.generate(system=system, user=prompt, schema=schema,
                                schema_name=model_cls.__name__,
                                max_output_tokens=max_output_tokens),
                timeout=policy.call_timeout_s,
            )
        except TimeoutError as e:
            budget.release(reservation)
            raise LLMError(f"no answer within {policy.call_timeout_s:.0f}s",
                           retryable=True) from e
        except BaseException:
            budget.release(reservation)
            raise
        total.add(budget.settle(reservation, resp.input_tokens, resp.output_tokens))
        pacer.correct(booking, resp.input_tokens + resp.output_tokens)
        return resp

    def on_retry(attempt: int, delay: float, e: BaseException) -> None:
        log.log("llm_retry", **ctx, attempt=attempt, wait_s=round(delay, 2),
                error=str(e)[:200])

    prompt = user
    for ask in range(policy.max_reasks + 1):
        resp = await with_retries(
            lambda p=prompt: one_attempt(p),  # type: ignore[misc]
            policy.retry,
            is_retryable=lambda e: isinstance(e, LLMError) and e.retryable,
            retry_after=lambda e: e.retry_after if isinstance(e, LLMError) else None,
            on_retry=on_retry,
        )
        if resp.finish_reason.lower() in ("length", "max_tokens"):
            problem = (f"your answer was cut off at {max_output_tokens} tokens. Report at "
                       "most 5 findings and keep each explanation under 60 words.")
        else:
            try:
                value = model_cls.model_validate_json(resp.text)
                return StructuredResult(value, total, resp.served_model, attempts, ask)
            except ValidationError as e:
                problem = f"{e.error_count()} validation error(s): {str(e)[:800]}"
        if ask == policy.max_reasks:
            raise StructuredOutputError(
                f"{model_cls.__name__} still invalid after {ask} re-ask(s): {problem[:400]}",
                raw=resp.text,
            )
        log.log("llm_reask", **ctx, reask=ask + 1, problem=problem[:200])
        prompt = user + _reask_suffix(problem, resp.text)

    raise AssertionError("unreachable")
