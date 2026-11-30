"""LLM clients behind one tiny interface.

Why plain HTTP (httpx) instead of the vendors' SDKs: SDKs add their own hidden retries and
timeouts. Retries/timeouts are part of *our* reliability story (phase 3), so we want exactly
one place that controls them, and we want to be able to read every byte we send.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from reviewbot.retry import retry_after_from


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int  # billed output, including reasoning/"thinking" tokens
    served_model: str  # the model name the API says it actually used
    finish_reason: str


class LLMError(Exception):
    """A failed LLM call. `retryable` tells the reliability layer whether to try again."""

    def __init__(self, message: str, *, retryable: bool, status: int | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after  # seconds the server asked us to wait, if it said


class LLMClient(Protocol):
    provider: str
    model: str

    async def generate(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        schema_name: str,
        max_output_tokens: int,
    ) -> LLMResponse: ...


def _raise_for_status(resp: httpx.Response, provider: str) -> None:
    if resp.status_code < 400:
        return
    retryable = resp.status_code in (408, 409, 429) or resp.status_code >= 500
    # Error bodies never contain our key (it's sent in a header), so a short snippet is safe.
    raise LLMError(
        f"{provider} HTTP {resp.status_code}: {resp.text[:300]}",
        retryable=retryable,
        status=resp.status_code,
        retry_after=retry_after_from(dict(resp.headers), resp.text),
    )


class GroqClient:
    """Groq's OpenAI-compatible chat API with strict JSON-schema output."""

    provider = "groq"
    URL = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, model: str, api_key: str, http: httpx.AsyncClient,
                 reasoning_effort: str | None = "low") -> None:
        self.model = model
        self._key = api_key
        self._http = http
        self._reasoning_effort = reasoning_effort

    async def generate(self, *, system: str, user: str, schema: dict[str, Any],
                       schema_name: str, max_output_tokens: int) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            },
            "max_completion_tokens": max_output_tokens,
            "temperature": 0,
        }
        if self._reasoning_effort:
            body["reasoning_effort"] = self._reasoning_effort
        try:
            resp = await self._http.post(
                self.URL, json=body, headers={"Authorization": f"Bearer {self._key}"}
            )
        except httpx.TimeoutException as e:
            raise LLMError(f"groq timeout: {e!r}", retryable=True) from e
        except httpx.TransportError as e:
            raise LLMError(f"groq network error: {e!r}", retryable=True) from e
        _raise_for_status(resp, "groq")
        data = resp.json()
        choice = data["choices"][0]
        usage = data.get("usage", {})
        return LLMResponse(
            text=choice["message"].get("content") or "",
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            served_model=str(data.get("model", self.model)),
            finish_reason=str(choice.get("finish_reason", "")),
        )


class GeminiClient:
    """Google Gemini generateContent API with JSON-schema output."""

    provider = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, model: str, api_key: str, http: httpx.AsyncClient,
                 thinking_level: str | None = None) -> None:
        self.model = model
        self._key = api_key
        self._http = http
        self._thinking_level = thinking_level

    async def generate(self, *, system: str, user: str, schema: dict[str, Any],
                       schema_name: str, max_output_tokens: int) -> LLMResponse:
        gen_config: dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": max_output_tokens,
            "temperature": 0,
        }
        if self._thinking_level:
            gen_config["thinkingConfig"] = {"thinkingLevel": self._thinking_level}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": gen_config,
        }
        try:
            resp = await self._http.post(
                self.URL.format(model=self.model), json=body,
                headers={"x-goog-api-key": self._key},
            )
        except httpx.TimeoutException as e:
            raise LLMError(f"gemini timeout: {e!r}", retryable=True) from e
        except httpx.TransportError as e:
            raise LLMError(f"gemini network error: {e!r}", retryable=True) from e
        _raise_for_status(resp, "gemini")
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            # e.g. the prompt itself was blocked by a safety filter
            raise LLMError(f"gemini returned no candidates: {json.dumps(data)[:300]}",
                           retryable=False)
        cand = candidates[0]
        parts = cand.get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        usage = data.get("usageMetadata", {})
        return LLMResponse(
            text=text,
            input_tokens=int(usage.get("promptTokenCount", 0)),
            output_tokens=int(usage.get("candidatesTokenCount", 0))
            + int(usage.get("thoughtsTokenCount", 0)),
            served_model=str(data.get("modelVersion", self.model)),
            finish_reason=str(cand.get("finishReason", "")),
        )
