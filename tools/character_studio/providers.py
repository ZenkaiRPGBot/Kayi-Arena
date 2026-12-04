"""Configurable AI research providers (Gemini, OpenRouter/OmniRoute adapters, and Mock)."""

from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from typing import Any

import httpx


class ProviderError(RuntimeError):
    """Raised when an AI provider call fails."""


class ResearchProvider(ABC):
    """Abstract provider interface for structured JSON character research."""

    name: str = "base"

    @abstractmethod
    async def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        """Return (parsed_json_dict, usage_dict)."""


class GeminiProvider(ResearchProvider):
    """Google Gemini API provider using generateContent with JSON output."""

    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite") -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-3.5-flash-lite"

    async def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        if not self.api_key:
            raise ProviderError("Gemini API key is not configured.")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"googleSearch": {}}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": max_tokens,
                "temperature": 0.2,
            },
        }
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        last_err = ""
        async with httpx.AsyncClient(timeout=45.0) as client:
            for attempt in range(3):
                try:
                    resp = await client.post(
                        url,
                        headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                        json=body,
                    )
                    if resp.status_code in {429, 500, 502, 503, 504}:
                        last_err = f"HTTP {resp.status_code}"
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        raise ProviderError(f"Gemini API HTTP {resp.status_code}: {resp.text[:240]}")
                    data = resp.json()
                    text = (
                        data.get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [{}])[0]
                        .get("text", "{}")
                    )
                    parsed = json.loads(text)
                    meta = data.get("usageMetadata") or {}
                    usage = {
                        "requests": 1,
                        "prompt_tokens": int(meta.get("promptTokenCount") or 0),
                        "completion_tokens": int(meta.get("candidatesTokenCount") or 0),
                        "total_tokens": int(meta.get("totalTokenCount") or 0),
                    }
                    return parsed, usage
                except (httpx.RequestError, json.JSONDecodeError) as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                    if attempt < 2:
                        await asyncio.sleep(0.8 * (attempt + 1))
                        continue
                    raise ProviderError(f"Gemini request failed: {last_err}") from exc
        raise ProviderError(f"Gemini request failed after retries: {last_err}")


class OpenRouterProvider(ResearchProvider):
    """OpenRouter-compatible provider interface for future expansion."""

    name = "openrouter"

    def __init__(self, api_key: str, model: str = "google/gemini-2.5-flash") -> None:
        self.api_key = api_key.strip()
        self.model = model.strip()

    async def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        if not self.api_key:
            raise ProviderError("OpenRouter API key is not configured.")
        raise ProviderError("OpenRouter provider is structured for future use; configure Gemini for V1.")


class OmniRouteProvider(ResearchProvider):
    """OmniRoute-compatible provider interface for future expansion."""

    name = "omniroute"

    def __init__(self, api_key: str, base_url: str = "", model: str = "") -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.strip()
        self.model = model.strip()

    async def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        if not self.api_key:
            raise ProviderError("OmniRoute API key is not configured.")
        raise ProviderError("OmniRoute provider is structured for future use; configure Gemini for V1.")


class MockResearchProvider(ResearchProvider):
    """Deterministic mock provider for offline tests and demos."""

    name = "mock"

    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self._responses = list(responses or [])
        self._idx = 0

    async def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        max_tokens: int = 2048,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        if self._idx < len(self._responses):
            out = self._responses[self._idx]
            self._idx += 1
        else:
            out = {"candidates": []}
        return out, {"requests": 1, "prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200}
