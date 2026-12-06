"""HTTP client wrapper for Ollama, Gemini, and OpenAI-compatible LLM providers."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from git_changelog_gen.config import AppConfig, ResolvedProvider


class LLMProviderError(RuntimeError):
    """Raised when an LLM request fails or returns an unexpected payload."""


def _strip_json_fences(text: str) -> str:
    """Remove markdown ```json ... ``` wrappers if an LLM includes them."""
    cleaned = text.strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def parse_json_response(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from an LLM text response, tolerating markdown code fences."""
    cleaned = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        # Attempt to locate the first JSON object in surrounding prose
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMProviderError(f"LLM did not return valid JSON: {raw_text[:200]!r}") from None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMProviderError(f"Failed to parse LLM JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise LLMProviderError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
    return parsed


class LLMClient:
    """Unified synchronous client for Ollama, Gemini, and OpenAI-compatible chat APIs."""

    def __init__(
        self,
        config: AppConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self._transport = transport

    def _build_http_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.config.request_timeout,
            transport=self._transport,
        )

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        provider: ResolvedProvider | None = None,
    ) -> str:
        """Send a completion prompt to the selected LLM provider and return raw text."""
        target = provider or self.config.resolve_provider()
        if target == "heuristic":
            raise LLMProviderError("Heuristic provider does not execute HTTP LLM calls.")

        with self._build_http_client() as client:
            if target == "ollama":
                return self._call_ollama(client, system_prompt, user_prompt)
            if target == "gemini":
                return self._call_gemini(client, system_prompt, user_prompt)
            if target == "openai":
                return self._call_openai(client, system_prompt, user_prompt)

        raise LLMProviderError(f"Unsupported LLM provider: {target}")

    def _call_ollama(self, client: httpx.Client, system_prompt: str, user_prompt: str) -> str:
        url = f"{self.config.ollama_base_url}/api/chat"
        payload = {
            "model": self.config.ollama_model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Ollama request failed: {exc}") from exc
        except ValueError as exc:
            raise LLMProviderError(f"Ollama returned invalid JSON: {exc}") from exc

        message = data.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
        if isinstance(data.get("response"), str):
            return str(data["response"])
        raise LLMProviderError(f"Unexpected Ollama response format: {data!r}")

    def _call_gemini(self, client: httpx.Client, system_prompt: str, user_prompt: str) -> str:
        if not self.config.gemini_api_key:
            raise LLMProviderError("GEMINI_API_KEY is required for the gemini provider.")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.gemini_model}:generateContent"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        try:
            response = client.post(
                url,
                params={"key": self.config.gemini_api_key},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Gemini request failed: {exc}") from exc
        except ValueError as exc:
            raise LLMProviderError(f"Gemini returned invalid JSON: {exc}") from exc

        try:
            candidates = data["candidates"]
            parts = candidates[0]["content"]["parts"]
            text = parts[0]["text"]
            if not isinstance(text, str):
                raise TypeError("text is not str")
            return text
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(f"Unexpected Gemini response format: {data!r}") from exc

    def _call_openai(self, client: httpx.Client, system_prompt: str, user_prompt: str) -> str:
        if not self.config.openai_api_key:
            raise LLMProviderError("OPENAI_API_KEY is required for the openai provider.")
        url = f"{self.config.openai_base_url}/chat/completions"
        payload = {
            "model": self.config.openai_model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {self.config.openai_api_key}"}
        try:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"OpenAI request failed: {exc}") from exc
        except ValueError as exc:
            raise LLMProviderError(f"OpenAI returned invalid JSON: {exc}") from exc

        try:
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("content is not str")
            return content
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(f"Unexpected OpenAI response format: {data!r}") from exc
