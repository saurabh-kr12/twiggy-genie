"""OpenAI-compatible LLM client: Gemini primary + Groq fallback with backoff & token accounting."""
import asyncio
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings

_PROVIDER_ENDPOINTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
}
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    pass


@dataclass
class LLMResult:
    message: dict[str, Any]
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def _provider_config(provider: str) -> tuple[str, str, str] | None:
    p = provider.strip().lower()
    if p == "gemini" and settings.gemini_api_key:
        return ("gemini", _PROVIDER_ENDPOINTS["gemini"], settings.gemini_api_key)
    if p == "groq" and settings.groq_api_key:
        return ("groq", _PROVIDER_ENDPOINTS["groq"], settings.groq_api_key)
    return None


def _provider_model(provider: str) -> str:
    return settings.gemini_model if provider == "gemini" else settings.groq_model


def _clean_messages_for_provider(messages: list[dict[str, Any]], provider: str) -> list[dict[str, Any]]:
    """Strip provider-specific extras when switching providers and avoid empty content on tool calls."""
    cleaned: list[dict[str, Any]] = []
    for m in messages:
        copy = dict(m)
        if copy.get("role") == "assistant" and copy.get("tool_calls"):
            # Gemini 3.5+ OpenAI-compat rejects non-empty or empty-string content alongside tool_calls.
            if not copy.get("content"):
                copy.pop("content", None)
            if provider != "gemini":
                # Strip Gemini-only thought_signature/extra_content if falling back to Groq.
                copy["tool_calls"] = [
                    {k: v for k, v in tc.items() if k in {"id", "type", "function"}}
                    for tc in copy["tool_calls"]
                ]
        cleaned.append(copy)
    return cleaned


class OpenAICompatLLM:
    """Calls Gemini primary and automatically fails over to Groq on 429/5xx/network errors."""

    def __init__(self, timeout_seconds: float = 20.0, max_retries_per_provider: int = 1) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_retries_per_provider = max_retries_per_provider

    def _ordered_providers(self) -> list[tuple[str, str, str, str]]:
        seen: set[str] = set()
        chain: list[tuple[str, str, str, str]] = []
        for name in (settings.llm_primary_provider, settings.llm_fallback_provider):
            if not name or name.lower() in seen:
                continue
            cfg = _provider_config(name)
            if cfg is not None:
                prov, url, api_key = cfg
                seen.add(prov)
                chain.append((prov, url, api_key, _provider_model(prov)))
        return chain

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        allow_tools: bool = True,
    ) -> LLMResult:
        providers = self._ordered_providers()
        if not providers:
            raise LLMError(
                "No LLM API key configured. Set GEMINI_API_KEY and/or GROQ_API_KEY in .env / Vercel."
            )

        last_error = "unknown LLM error"
        timeout = httpx.Timeout(self.timeout_seconds, connect=5.0)
        async with httpx.AsyncClient(timeout=timeout) as http:
            for provider, url, api_key, model in providers:
                payload: dict[str, Any] = {
                    "model": model,
                    "messages": _clean_messages_for_provider(messages, provider),
                }
                if tools:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto" if allow_tools else "none"

                if provider == "gemini":
                    # Do NOT send temperature/penalties to Gemini 3.5+/Helium (penalties throw 400).
                    if settings.gemini_reasoning_effort:
                        payload["reasoning_effort"] = settings.gemini_reasoning_effort
                else:
                    payload["temperature"] = 0.2

                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }

                for attempt in range(self.max_retries_per_provider + 1):
                    try:
                        resp = await http.post(url, headers=headers, json=payload)
                    except httpx.HTTPError as exc:
                        last_error = f"{provider} network error: {exc}"
                        if attempt < self.max_retries_per_provider:
                            await asyncio.sleep(0.6 * (2**attempt))
                            continue
                        break

                    if resp.status_code == 200:
                        data = resp.json()
                        msg = data["choices"][0]["message"]
                        usage = data.get("usage") or {}
                        return LLMResult(
                            message=msg,
                            provider=provider,
                            model=data.get("model") or model,
                            prompt_tokens=int(usage.get("prompt_tokens") or 0),
                            completion_tokens=int(usage.get("completion_tokens") or 0),
                            total_tokens=int(usage.get("total_tokens") or 0),
                        )

                    snippet = resp.text[:300]
                    last_error = f"{provider} ({model}) HTTP {resp.status_code}: {snippet}"
                    if resp.status_code in _RETRYABLE_STATUS:
                        if attempt < self.max_retries_per_provider:
                            retry_after = resp.headers.get("retry-after")
                            delay = float(retry_after) if retry_after and retry_after.isdigit() else 0.7 * (2**attempt)
                            await asyncio.sleep(min(delay, 3.0))
                            continue
                        break  # Fail over to next provider.
                    # Non-retryable 4xx (e.g. model retired or schema mismatch): fail over immediately.
                    break

        raise LLMError(last_error)