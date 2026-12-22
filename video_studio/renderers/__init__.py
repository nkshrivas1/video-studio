"""Plugin-friendly rendering engine abstraction for Video Studio."""

from renderers.base import RendererBackend, RenderResult
from renderers.registry import get_backend, list_backends, register_backend, resolve_backend

__all__ = [
    "RendererBackend",
    "RenderResult",
    "get_backend",
    "list_backends",
    "register_backend",
    "resolve_backend",
]
