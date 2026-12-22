"""Tests for scene schema, renderers (Pillow + HyperFrames fallback), caching, and AI orchestration."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import threading
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from ai_providers.ollama import OllamaProvider
from ai_providers.orchestrator import validate_ai_beat_payload
from ai_providers.pricing import estimate_cost_usd
from cache_manager import RenderCacheManager
from composition_renderer import get_scene_thumbnail, render_composition
from renderers import list_backends, resolve_backend
from renderers.hyperframes_renderer import HyperFramesRenderer, build_hyperframes_html
from renderers.pillow_renderer import PillowRenderer
from scene_schema import (
    BarDatum,
    Composition,
    SceneItem,
    ThemeConfig,
    compute_scene_hash,
    legacy_events_to_composition,
)


def _make_cache(tmp_path: Path) -> RenderCacheManager:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return RenderCacheManager(tmp_path / "cache", conn, threading.Lock(), max_mb=64)


def test_scene_hash_tracks_dependencies():
    theme = ThemeConfig()
    s1 = SceneItem(id="s1", type="kinetic_title", start=0, end=2, headline="Hello")
    h1 = compute_scene_hash(s1, theme, width=640, height=360, fps=15, quality_tier="preview")
    h1_same = compute_scene_hash(s1, theme, width=640, height=360, fps=15, quality_tier="preview")
    assert h1 == h1_same

    # Changing quality tier, theme accent, or text produces distinct hash
    assert h1 != compute_scene_hash(s1, theme, width=640, height=360, fps=15, quality_tier="final")
    assert h1 != compute_scene_hash(s1, theme.model_copy(update={"accent_color": "#0055FF"}), width=640, height=360, fps=15, quality_tier="preview")
    assert h1 != compute_scene_hash(s1.model_copy(update={"headline": "Updated"}), theme, width=640, height=360, fps=15, quality_tier="preview")


def test_new_pillow_scene_types_and_hyperframes_escaping(tmp_path: Path):
    pr = PillowRenderer()
    theme = ThemeConfig()
    for sc in (
        SceneItem(id="p1", type="product_reveal", start=0, end=2, headline="Launch Kit", subtext="Modular CPU engine"),
        SceneItem(id="i1", type="infographic_bar", start=0, end=2, headline="Speedup", bars=[BarDatum(label="Cold", value=100), BarDatum(label="Warm", value=12)]),
        SceneItem(id="c1", type="cinematic_caption", start=0, end=2, headline="Less Compute More Control"),
    ):
        frame = pr.render_scene_frame(sc, theme, width=480, height=270, t_norm=0.5)
        assert frame.size == (480, 270)

    # HyperFrames HTML escapes user/AI text (no script injection!)
    xss_scene = SceneItem(id="x1", type="kinetic_title", start=0, end=2, headline='<script>alert(1)</script>')
    html_out = build_hyperframes_html(xss_scene, theme, width=640, height=360)
    assert "<script>" not in html_out
    assert "&lt;script&gt;" in html_out

    # Renderer registry reports pillow available and hyperframes cleanly fallback-capable
    names = {b["name"]: b for b in list_backends()}
    assert names["pillow"]["available"] is True
    assert "hyperframes" in names
    assert resolve_backend("hyperframes").name == "hyperframes"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg not installed")
def test_incremental_scene_caching_preview_and_final(tmp_path: Path):
    cache = _make_cache(tmp_path)
    comp = Composition(
        id="cmp_cache_test",
        title="Cache Test",
        width=640,
        height=360,
        fps=15,
        scenes=[
            SceneItem(id="sc1", track_id="trk_graphics", type="kinetic_title", start=0.0, end=1.2, headline="Scene One"),
            SceneItem(id="sc2", track_id="trk_graphics", type="metric_pulse", start=1.2, end=2.4, headline="Savings", metric_text="85%"),
        ],
    )

    out_preview = tmp_path / "preview.mp4"
    r1 = render_composition(comp, cache, out_preview, quality_tier="preview")
    assert r1["cache_misses"] == 2 and r1["cache_hits"] == 0
    assert out_preview.is_file() and out_preview.stat().st_size > 1000

    # Unchanged re-preview hits 100% cache!
    r2 = render_composition(comp, cache, out_preview, quality_tier="preview")
    assert r2["cache_hits"] == 2 and r2["cache_misses"] == 0

    # Editing ONLY sc2 re-renders ONLY sc2 and reuses cached sc1
    comp.scenes[1].headline = "Updated Savings"
    r3 = render_composition(comp, cache, out_preview, quality_tier="preview")
    assert r3["cache_hits"] == 1 and r3["cache_misses"] == 1

    # Final export uses separate tier cache (does not collide with preview)
    out_final = tmp_path / "final.mp4"
    r_final = render_composition(comp, cache, out_final, quality_tier="final")
    assert r_final["cache_misses"] == 2 and r_final["quality_tier"] == "final"

    # Cached scene thumbnail works & invalidation clears entries
    thumb = get_scene_thumbnail(comp, comp.scenes[0], cache)
    assert thumb.is_file() and thumb.suffix == ".png"
    removed = cache.invalidate_composition(comp.id, scene_id="sc2")
    assert removed >= 1


def test_ai_validation_pricing_and_ollama_adapter():
    raw = {
        "beats": [
            {"start": 1.0, "end": 3.5, "type": "kinetic_title", "headline": "Zero Credits"},
            {"start": 4.0, "end": 6.0, "type": "evil_code_exec", "headline": "Safe Fallback"},
            {"start": 8.0, "end": 7.0, "type": "callout_card", "headline": "Invalid Span"},
            "not-a-dict",
        ]
    }
    validated = validate_ai_beat_payload(raw, duration_sec=20.0)
    assert len(validated) == 2
    assert validated[0]["type"] == "kinetic_title"
    assert validated[1]["type"] == "callout_card"

    # Pricing: Ollama & local always $0.00; cloud providers track accurately
    assert estimate_cost_usd("ollama", "llama3.2:3b", total_tokens=50000) == 0.0
    assert estimate_cost_usd("local", "", total_tokens=50000) == 0.0
    assert estimate_cost_usd("gemini", "gemini-2.5-flash", tokens_in=1000, tokens_out=500) > 0.0
    assert estimate_cost_usd("openai", "gpt-4o-mini", tokens_in=1000, tokens_out=500) > 0.0

    # Mock Ollama HTTP response cleanly
    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def read(self):
            return b'{"model":"llama3.2:3b","response":"{\\"beats\\":[]}","prompt_eval_count":42,"eval_count":18}'

    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        res = OllamaProvider().generate_json("Return JSON")
    assert res.ok is True
    assert res.total_tokens == 60
    assert res.cost_usd == 0.0


def test_legacy_events_to_composition_converter():
    comp = legacy_events_to_composition(
        title="Demo",
        width=1920,
        height=1080,
        fps=30,
        duration_sec=10.0,
        theme_dict={"id": "d01_braun_swiss_orange", "bg": "#F3F4F7", "card": "#FFFFFF", "ink": "#11151C", "accent": "#FF5500"},
        events=[{"kind": "pip_graphic", "variant": "metric_pulse", "start": 1.5, "end": 4.0, "headline": "Cut Time", "metric_text": "-40%"}],
        transcript={"segments": [{"start": 0.5, "end": 3.0, "text": "Hello world", "words": []}]},
        source_name="clip.mp4",
    )
    assert len(comp.scenes) == 2
    assert len(comp.subtitles) == 1
    assert comp.duration_sec == 10.0
