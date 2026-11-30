"""A scripted LLM for tests and dry runs. No network, no cost, fully deterministic."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from reviewbot.diff.render import estimate_tokens
from reviewbot.llm.client import LLMResponse

# Given (schema_name, system, user) return the raw text the "model" answers with,
# or raise an exception to simulate a failure.
Responder = Callable[[str, str, str], str]


class FakeLLM:
    provider = "fake"

    def __init__(self, responder: Responder, model: str = "fake-model") -> None:
        self.model = model
        self._responder = responder
        self.calls: list[dict[str, str]] = []

    async def generate(self, *, system: str, user: str, schema: dict[str, Any],
                       schema_name: str, max_output_tokens: int) -> LLMResponse:
        self.calls.append({"schema_name": schema_name, "system": system, "user": user})
        text = self._responder(schema_name, system, user)
        return LLMResponse(
            text=text,
            input_tokens=estimate_tokens(system + user),
            output_tokens=estimate_tokens(text),
            served_model=self.model,
            finish_reason="stop",
        )
