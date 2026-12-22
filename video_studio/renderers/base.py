"""
Abstract renderer backend contract for Video Studio.

Allows Pillow/NumPy, HyperFrames, or future community plugins to render
the exact same validated Composition / SceneItem JSON schema without
locking core video workflows to any single engine.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from scene_schema import SceneItem, ThemeConfig


@dataclass
class RenderResult:
    output_path: Path
    renderer_used: str
    cache_hit: bool = False
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class RendererBackend(ABC):
    """Base interface implemented by all motion graphics rendering engines."""

    name: str = "base"
    display_name: str = "Base Renderer"
    description: str = ""

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this backend's runtime dependencies are installed."""

    def capabilities(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "available": self.is_available(),
            "supports_gpu": False,
            "cpu_friendly": True,
            "scene_types": [
                "kinetic_title",
                "lower_third",
                "callout_card",
                "metric_pulse",
                "checklist_card",
                "product_reveal",
                "infographic_bar",
                "cinematic_caption",
            ],
        }

    @abstractmethod
    def render_scene_frame(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        width: int,
        height: int,
        t_norm: float,
    ) -> Image.Image:
        """Render a single RGBA/RGB frame for a scene at normalized time t_norm in [0, 1]."""

    @abstractmethod
    def render_scene_clip(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        preset: str = "veryfast",
        crf: str = "22",
        cancel_event: threading.Event | None = None,
    ) -> RenderResult:
        """Render a standalone MP4 segment for a single scene (used by scene-level cache)."""

    def render_thumbnail(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        output_path: Path,
        width: int = 480,
        height: int = 270,
        t_norm: float = 0.45,
    ) -> Path:
        """Render a fast PNG thumbnail of a scene for timeline cards & previews."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        frame = self.render_scene_frame(scene, theme, width=width, height=height, t_norm=t_norm)
        frame.convert("RGB").save(output_path, format="PNG", optimize=True)
        return output_path
