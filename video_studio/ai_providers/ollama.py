"""
Local Ollama AI adapter for zero-API-cost, privacy-preserving creative direction.

Configurable via environment:
- OLLAMA_BASE_URL (default: http://127.0.0.1:11434)
- OLLAMA_MODEL    (default: llama3.2:3b)
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from ai_providers.base import AIProvider, AIResult


def ollama_base_url() -> str:
    return (os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434").rstrip("/")


def ollama_default_model() -> str:
    return os.environ.get("OLLAMA_MODEL", "llama3.2:3b").strip() or "llama3.2:3b"


def ollama_status(timeout: float = 1.5) -> dict[str, Any]:
    """Quick non-blocking check for a reachable local Ollama server & pulled models."""
    base = ollama_base_url()
    model = ollama_default_model()
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name") for m in (data.get("models") or []) if m.get("name")]
        return {
            "available": True,
            "base_url": base,
            "configured_model": model,
            "installed_models": models,
        }
    except Exception as exc:
        return {
            "available": False,
            "base_url": base,
            "configured_model": model,
            "installed_models": [],
            "error": f"{type(exc).__name__}: {exc}",
        }


class OllamaProvider(AIProvider):
    name = "ollama"

    def __init__(self, base_url: str | None = None, model: str | None = None) -> None:
        self.base_url = (base_url or ollama_base_url()).rstrip("/")
        self.model = model or ollama_default_model()

    def is_available(self, api_key: str = "") -> bool:
        return bool(ollama_status(timeout=1.0).get("available"))

    def generate_json(self, prompt: str, *, api_key: str = "", timeout: int = 45) -> AIResult:
        url = f"{self.base_url}/api/generate"
        payload = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.2},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = data.get("response") or "{}"
            parsed = json.loads(raw)
            tok_in = int(data.get("prompt_eval_count") or 0)
            tok_out = int(data.get("eval_count") or 0)
            return AIResult(
                ok=isinstance(parsed, dict),
                provider=self.name,
                model=data.get("model") or self.model,
                payload=parsed if isinstance(parsed, dict) else None,
                tokens_in=tok_in,
                tokens_out=tok_out,
                total_tokens=tok_in + tok_out,
                cost_usd=0.0,
            )
        except Exception as exc:
            return AIResult(
                ok=False,
                provider=self.name,
                model=self.model,
                error=f"{type(exc).__name__}: {exc}",
                cost_usd=0.0,
            )
