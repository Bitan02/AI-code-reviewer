"""One structured LLM call: budget check → call → validate with Pydantic.

Phase 3 adds retries with backoff and "re-ask with the validation error attached" here; this
is deliberately the single choke point every LLM call goes through.
"""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel, ValidationError

from reviewbot.diff.render import estimate_tokens
from reviewbot.llm.budget import BudgetTracker
from reviewbot.llm.client import LLMClient, LLMError
from reviewbot.llm.schema import llm_schema
from reviewbot.models import Usage

T = TypeVar("T", bound=BaseModel)


class StructuredOutputError(Exception):
    """The model answered, but not with valid data for the expected schema."""

    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


async def call_structured(
    client: LLMClient,
    budget: BudgetTracker,
    model_cls: type[T],
    *,
    system: str,
    user: str,
    max_output_tokens: int,
) -> tuple[T, Usage, str]:
    """Returns (validated object, usage of this call, model name the API reported)."""
    reservation = budget.reserve(estimate_tokens(system + user), max_output_tokens)
    try:
        resp = await client.generate(
            system=system,
            user=user,
            schema=llm_schema(model_cls),
            schema_name=model_cls.__name__,
            max_output_tokens=max_output_tokens,
        )
    except BaseException:
        budget.release(reservation)
        raise
    usage = budget.settle(reservation, resp.input_tokens, resp.output_tokens)

    if resp.finish_reason.lower() in ("length", "max_tokens"):
        raise LLMError(
            f"output cut off at max_output_tokens={max_output_tokens} "
            f"(finish_reason={resp.finish_reason})",
            retryable=False,
        )
    try:
        return model_cls.model_validate_json(resp.text), usage, resp.served_model
    except ValidationError as e:
        raise StructuredOutputError(
            f"{model_cls.__name__} validation failed: {e.error_count()} error(s): "
            f"{str(e)[:400]}",
            raw=resp.text,
        ) from e
