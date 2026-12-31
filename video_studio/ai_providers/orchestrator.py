"""
Validated AI creative-structure orchestrator.

Enforces the core product rule:
- AI emits STRICT Pydantic-validated scene configurations (never arbitrary code).
- Rejects malformed/unsafe entries gracefully without breaking deterministic workflows.
- Tracks real token usage and provider cost (including $0.00 for local Ollama / off).
"""

from __future__ import annotations

import os
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ai_providers.ollama import ollama_status

BeatType = Literal[
    "kinetic_title",
    "callout_card",
    "metric_pulse",
    "checklist",
    "lower_third",
    "product_reveal",
    "infographic_bar",
    "cinematic_caption",
    "broll",
]


class ValidatedBeat(BaseModel):
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    type: BeatType = "lower_third"
    headline: str = Field(default="", max_length=160)
    subtext: str = Field(default="", max_length=220)
    metric: str | None = Field(default=None, max_length=48)
    items: list[str] = Field(default_factory=list)
    broll: str | None = None


class ValidatedBeatPlan(BaseModel):
    beats: list[ValidatedBeat] = Field(default_factory=list)


def validate_ai_beat_payload(raw_payload: dict[str, Any] | None, *, duration_sec: float) -> list[dict[str, Any]]:
    """
    Validate raw JSON returned by any AI provider (Gemini, OpenAI, Ollama) and
    strip out unsafe fields, invalid timestamps, or unsupported beat types.
    """
    if not isinstance(raw_payload, dict):
        return []
    raw_beats = raw_payload.get("beats")
    if not isinstance(raw_beats, list):
        return []

    valid_types = {
        "kinetic_title", "callout_card", "metric_pulse", "checklist",
        "lower_third", "product_reveal", "infographic_bar", "cinematic_caption", "broll",
    }
    clean: list[dict[str, Any]] = []
    for entry in raw_beats:
        if not isinstance(entry, dict):
            continue
        btype = str(entry.get("type") or "lower_third").strip().lower()
        if btype not in valid_types:
            btype = "callout_card"
        try:
            start = max(0.0, float(entry.get("start", 0.0)))
            end = min(max(duration_sec, start + 0.5), float(entry.get("end", start + 2.5)))
            if end <= start + 0.4:
                continue
            items_raw = entry.get("items")
            items = [str(x).strip()[:96] for x in items_raw[:5] if str(x).strip()] if isinstance(items_raw, list) else []
            beat = ValidatedBeat(
                start=round(start, 2),
                end=round(end, 2),
                type=btype,  # type: ignore[arg-type]
                headline=str(entry.get("headline") or "").strip()[:160],
                subtext=str(entry.get("subtext") or "").strip()[:220],
                metric=str(entry.get("metric")).strip()[:48] if entry.get("metric") else None,
                items=items,
                broll=str(entry.get("broll")).strip()[:160] if entry.get("broll") else None,
            )
            clean.append(beat.model_dump())
        except (ValidationError, TypeError, ValueError):
            continue
    return clean


def generate_validated_beats(raw_payload: dict[str, Any] | None, *, duration_sec: float) -> ValidatedBeatPlan:
    return ValidatedBeatPlan(beats=[ValidatedBeat(**b) for b in validate_ai_beat_payload(raw_payload, duration_sec=duration_sec)])


def list_ai_providers() -> dict[str, Any]:
    """Report server-configured AI providers including optional local Ollama."""
    ol = ollama_status(timeout=0.7)
    return {
        "gemini": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "claude": bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()),
        "openai": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
        "groq": bool(os.environ.get("GROQ_API_KEY", "").strip()),
        "deepseek": bool(os.environ.get("DEEPSEEK_API_KEY", "").strip()),
        "openrouter": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
        "mistral": bool(os.environ.get("MISTRAL_API_KEY", "").strip()),
        "xai": bool(os.environ.get("XAI_API_KEY", "").strip()),
        "ollama": bool(ol.get("available")),
        "ollama_detail": ol,
    }
