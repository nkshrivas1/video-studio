"""Shared AI provider contract & structured usage accounting."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AIResult:
    ok: bool
    provider: str
    model: str = ""
    payload: dict[str, Any] | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class AIProvider(ABC):
    name: str = "base"

    @abstractmethod
    def is_available(self, api_key: str = "") -> bool:
        """Return True if credentials or local endpoint are configured."""

    @abstractmethod
    def generate_json(self, prompt: str, *, api_key: str = "", timeout: int = 30) -> AIResult:
        """Request strict JSON output (never executable code)."""
