from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml


@dataclass
class Config:
    base_url: str
    model: str
    api_key: str = ""
    max_turns: int = 40
    max_seconds: float = 900
    max_tokens: int = 6144
    token_budget: int = 250000
    context_chars: int = 24000
    request_timeout: float = 240
    vision: bool = True
    shell: bool = True
    reasoning_effort: str = ""

    @classmethod
    def _validate(cls, config: Config) -> Config:
        if not config.base_url or not config.model:
            raise ValueError("Set PPT_AGENT_BASE_URL and PPT_AGENT_MODEL (or --base-url/--model).")
        parsed = urlsplit(config.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) API base without credentials, query, or fragment")
        for key in ("max_turns", "max_seconds", "max_tokens", "token_budget", "context_chars", "request_timeout"):
            if getattr(config, key) <= 0:
                raise ValueError(f"{key} must be positive")
        if config.context_chars < 16000:
            raise ValueError("context_chars must be at least 16000")
        return config

    @classmethod
    def from_env(cls, **overrides: Any) -> Config:
        values: dict[str, Any] = {
            "base_url": os.getenv("PPT_AGENT_BASE_URL", os.getenv("LLM_BASE_URL", "")),
            "model": os.getenv("PPT_AGENT_MODEL", os.getenv("LLM_MODEL", "")),
            "api_key": os.getenv("PPT_AGENT_API_KEY", os.getenv("LLM_API_KEY", "")),
            "reasoning_effort": os.getenv("PPT_AGENT_REASONING_EFFORT", ""),
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls._validate(cls(**values))

    @classmethod
    def from_yaml(cls, path: str | Path, **overrides: Any) -> Config:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        runtime = raw.get("agent_runtime", {}) if isinstance(raw, dict) else {}
        allowed = {
            "base_url",
            "model",
            "api_key",
            "max_turns",
            "max_seconds",
            "max_tokens",
            "token_budget",
            "context_chars",
            "request_timeout",
            "vision",
            "shell",
            "reasoning_effort",
        }
        values = {k: v for k, v in runtime.items() if k in allowed}
        if not values.get("api_key"):
            values["api_key"] = os.getenv("PPT_AGENT_API_KEY", os.getenv("LLM_API_KEY", ""))
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls._validate(cls(**values))
