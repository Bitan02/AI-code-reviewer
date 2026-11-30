"""Create LLM clients and pacers from a "provider:model" spec. Shared by CLI and benchmark."""

from __future__ import annotations

import httpx

from reviewbot.config import Settings
from reviewbot.llm.client import GeminiClient, GroqClient, LLMClient
from reviewbot.llm.pacing import NoPacer, Pacer

HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)


class ConfigError(Exception):
    pass


def split_spec(spec: str) -> tuple[str, str]:
    provider, sep, model = spec.partition(":")
    if not sep or not model:
        raise ConfigError(f"model spec must be provider:model-id, got {spec!r}")
    return provider, model


def make_client(spec: str, settings: Settings, http: httpx.AsyncClient) -> LLMClient:
    provider, model = split_spec(spec)
    if provider == "groq":
        if settings.groq_api_key is None:
            raise ConfigError("GROQ_API_KEY is not set (put it in .env)")
        return GroqClient(model, settings.groq_api_key.get_secret_value(), http)
    if provider == "gemini":
        if settings.gemini_api_key is None:
            raise ConfigError("GEMINI_API_KEY is not set (put it in .env)")
        return GeminiClient(model, settings.gemini_api_key.get_secret_value(), http)
    raise ConfigError(f"unknown provider {provider!r}; use groq or gemini")


def make_pacer(provider: str, settings: Settings) -> Pacer:
    if provider == "groq":
        return Pacer(tokens_per_minute=settings.reviewbot_groq_tpm,
                     requests_per_minute=settings.reviewbot_groq_rpm)
    if provider == "gemini":
        return Pacer(tokens_per_minute=settings.reviewbot_gemini_tpm,
                     requests_per_minute=settings.reviewbot_gemini_rpm)
    return NoPacer()
