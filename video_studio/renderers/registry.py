"""
Extensible renderer backend registry.

Third-party plugins can register custom RendererBackend subclasses via:
    from renderers.registry import register_backend
    register_backend(MyCustomRenderer())
"""

from __future__ import annotations

import os
from typing import Any

from renderers.base import RendererBackend
from renderers.hyperframes_renderer import HyperFramesRenderer
from renderers.pillow_renderer import PillowRenderer

_BACKENDS: dict[str, RendererBackend] = {}
_DEFAULT_INITIALIZED = False


def _ensure_defaults() -> None:
    global _DEFAULT_INITIALIZED
    if _DEFAULT_INITIALIZED:
        return
    _DEFAULT_INITIALIZED = True
    register_backend(PillowRenderer())
    register_backend(HyperFramesRenderer())


def register_backend(backend: RendererBackend) -> None:
    _BACKENDS[backend.name] = backend


def get_backend(name: str) -> RendererBackend | None:
    _ensure_defaults()
    return _BACKENDS.get((name or "").strip().lower())


def list_backends() -> list[dict[str, Any]]:
    _ensure_defaults()
    return [b.capabilities() for b in _BACKENDS.values()]


def resolve_backend(requested: str | None = None, *, fallback: str = "pillow") -> RendererBackend:
    """Resolve requested backend, falling back safely to Pillow if missing/unavailable."""
    _ensure_defaults()
    target = (requested or os.environ.get("DEFAULT_RENDERER", "pillow")).strip().lower()
    backend = _BACKENDS.get(target)
    if backend is not None and backend.is_available():
        return backend
    if target == "hyperframes" and backend is not None:
        # HyperFramesRenderer itself safely falls back & records requested_backend metadata
        return backend
    fb = _BACKENDS.get(fallback)
    if fb is not None:
        return fb
    return next(iter(_BACKENDS.values()))
