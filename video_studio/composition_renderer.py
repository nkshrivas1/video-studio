"""
Incremental scene-cached Composition renderer for Video Studio.

Renders a validated Composition JSON into either:
- 'preview' profile (low-res 640x360, 15fps, ultrafast, crf 30)
- 'final' profile   (full composition resolution, 30fps, veryfast, crf 21)

Only scenes whose content-addressed SHA-256 hash changed are re-rendered;
unchanged scenes reuse cached MP4 segments directly via FFmpeg concat!
"""

from __future__ import annotations

import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from cache_manager import QUALITY_PROFILES, RenderCacheManager, resolve_profile_dimensions
from renderers import resolve_backend
from scene_schema import Composition, SceneItem, compute_scene_hash


def get_scene_thumbnail(
    comp: Composition,
    scene: SceneItem,
    cache: RenderCacheManager,
    *,
    width: int = 480,
    height: int = 270,
) -> Path:
    """Return a cached PNG thumbnail for a single scene (instant on cache hit)."""
    tkey = f"thumb_{compute_scene_hash(scene, comp.theme, width=width, height=height, fps=1.0, quality_tier='thumb', renderer_backend=comp.renderer_backend)}"
    cached = cache.get(tkey)
    if cached is not None:
        return cached
    out_path = cache.target_path(tkey, kind="thumbnail", ext=".png")
    backend = resolve_backend(comp.renderer_backend)
    backend.render_thumbnail(scene, comp.theme, output_path=out_path, width=width, height=height)
    cache.put(
        tkey,
        out_path,
        kind="thumbnail",
        scene_id=scene.id,
        composition_id=comp.id,
        renderer_backend=backend.name,
        quality_tier="thumb",
        deps={"scene_id": scene.id, "theme_id": comp.theme.id},
    )
    return out_path


def render_composition(
    comp: Composition,
    cache: RenderCacheManager,
    output_path: Path,
    *,
    quality_tier: str = "preview",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """
    Incrementally render all visual/motion scenes of a Composition into output_path.
    Zero AI calls required — pure deterministic rendering with scene-level caching.
    """
    t0 = time.time()
    tier = "preview" if quality_tier == "preview" else "final"
    prof = QUALITY_PROFILES[tier]
    tw, th, fps = resolve_profile_dimensions(comp.width, comp.height, tier)

    hidden_tracks = {t.id for t in comp.tracks if t.hidden}
    renderable_types = {
        "kinetic_title", "lower_third", "callout_card", "metric_pulse",
        "checklist_card", "product_reveal", "infographic_bar", "cinematic_caption",
        "image_overlay",
    }
    scenes = [
        s for s in comp.sorted_scenes(enabled_only=True)
        if s.track_id not in hidden_tracks and s.type in renderable_types
    ]
    if not scenes:
        # Fallback placeholder plate so empty compositions still preview cleanly
        scenes = [
            SceneItem(
                id="sc_empty_plate",
                track_id="trk_graphics",
                type="kinetic_title",
                label=comp.title,
                start=0.0,
                end=max(1.5, min(comp.duration_sec or 3.0, 4.0)),
                headline=comp.title or "Empty Composition",
            )
        ]

    backend = resolve_backend(comp.renderer_backend)
    segment_paths: list[Path] = []
    cache_hits = 0
    cache_misses = 0
    total = len(scenes)
    renderer_used_set: set[str] = set()

    for idx, scene in enumerate(scenes):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Render cancelled by user")

        pct_base = 5.0 + (idx / max(1, total)) * 80.0
        s_hash = compute_scene_hash(
            scene,
            comp.theme,
            width=tw,
            height=th,
            fps=fps,
            quality_tier=tier,
            renderer_backend=comp.renderer_backend,
        )
        cached = cache.get(s_hash)
        if cached is not None:
            cache_hits += 1
            segment_paths.append(cached)
            renderer_used_set.add("cache")
            if on_progress:
                on_progress(pct_base, f"Reusing cached scene {idx+1}/{total}: {scene.label or scene.type}")
            continue

        cache_misses += 1
        seg_path = cache.target_path(s_hash, kind="scene", ext=".mp4")
        if on_progress:
            on_progress(pct_base, f"Rendering scene {idx+1}/{total}: {scene.label or scene.type}")
        res = backend.render_scene_clip(
            scene,
            comp.theme,
            output_path=seg_path,
            width=tw,
            height=th,
            fps=fps,
            preset=prof["preset"],
            crf=prof["crf"],
            cancel_event=cancel_event,
        )
        renderer_used_set.add(res.renderer_used)
        cache.put(
            s_hash,
            seg_path,
            kind="scene",
            scene_id=scene.id,
            composition_id=comp.id,
            renderer_backend=res.renderer_used,
            quality_tier=tier,
            deps={
                "scene_id": scene.id,
                "theme_id": comp.theme.id,
                "width": tw,
                "height": th,
                "fps": fps,
                "quality_tier": tier,
            },
        )
        segment_paths.append(seg_path)

    # Concatenate cached + freshly rendered MP4 segments via zero-reencode stream copy
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress(90.0, f"Assembling {tier} MP4 ({cache_hits} cached, {cache_misses} rendered)")

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as cf:
        list_file = Path(cf.name)
        for sp in segment_paths:
            escaped = str(sp.resolve()).replace("'", "'\\''")
            cf.write(f"file '{escaped}'\n")
    try:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy", "-movflags", "+faststart",
            str(output_path),
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        if proc.returncode != 0:
            # Safe fallback re-encode if stream params differed across plugins
            cmd_fb = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_file),
                "-c:v", "libx264", "-preset", prof["preset"], "-crf", prof["crf"],
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(output_path),
            ]
            proc2 = subprocess.run(cmd_fb, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
            if proc2.returncode != 0:
                raise RuntimeError(f"Composition concat failed: {proc2.stderr.strip()[-400:]}")
    finally:
        list_file.unlink(missing_ok=True)

    cache.prune()
    elapsed = round(time.time() - t0, 2)
    size_mb = round((output_path.stat().st_size / (1024 * 1024)) if output_path.is_file() else 0.0, 2)
    if on_progress:
        on_progress(100.0, "Done")

    return {
        "composition_id": comp.id,
        "quality_tier": tier,
        "resolution": f"{tw}x{th}",
        "fps": fps,
        "scenes_total": total,
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "renderers_used": sorted(renderer_used_set),
        "requested_backend": comp.renderer_backend,
        "output_path": str(output_path),
        "size_mb": size_mb,
        "elapsed_sec": elapsed,
    }
