"""Typed application configuration loaded from environment variables and `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ProviderName = Literal["auto", "ollama", "gemini", "openai", "heuristic"]
ResolvedProvider = Literal["ollama", "gemini", "openai", "heuristic"]

VALID_PROVIDERS: frozenset[str] = frozenset({"auto", "ollama", "gemini", "openai", "heuristic"})


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Configuration for LLM providers and repository inspection."""

    llm_provider: ProviderName = "auto"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.0-flash"
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    request_timeout: float = 30.0

    @classmethod
    def from_env(
        cls,
        dotenv_path: Path | None = None,
        provider_override: str | None = None,
    ) -> AppConfig:
        """Load configuration from `.env` (if present) and environment variables."""
        if dotenv_path is not None:
            load_dotenv(dotenv_path=dotenv_path, override=False)
        else:
            load_dotenv(override=False)

        raw_provider = (provider_override or os.getenv("LLM_PROVIDER", "auto")).strip().lower()
        if raw_provider not in VALID_PROVIDERS:
            allowed = ", ".join(sorted(VALID_PROVIDERS))
            raise ValueError(
                f"Unsupported LLM_PROVIDER {raw_provider!r}. Expected one of: {allowed}"
            )

        raw_timeout = os.getenv("REQUEST_TIMEOUT", "30.0").strip()
        try:
            timeout = float(raw_timeout)
        except ValueError as exc:
            raise ValueError(f"Invalid REQUEST_TIMEOUT value: {raw_timeout!r}") from exc

        gemini_key = os.getenv("GEMINI_API_KEY", "").strip() or None
        openai_key = os.getenv("OPENAI_API_KEY", "").strip() or None

        return cls(
            llm_provider=raw_provider,  # type: ignore[arg-type]
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2").strip() or "llama3.2",
            gemini_api_key=gemini_key,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
            or "gemini-2.0-flash",
            openai_api_key=openai_key,
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
            request_timeout=timeout,
        )

    def resolve_provider(self) -> ResolvedProvider:
        """Resolve `"auto"` into a concrete provider based on available credentials/settings."""
        if self.llm_provider != "auto":
            return self.llm_provider  # type: ignore[return-value]
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        if os.getenv("OLLAMA_MODEL") or os.getenv("OLLAMA_BASE_URL"):
            return "ollama"
        return "heuristic"
