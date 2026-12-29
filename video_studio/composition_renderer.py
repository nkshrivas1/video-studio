"""
Incremental scene-cached Composition renderer for Video Studio.

Renders a validated Composition JSON into either:
- 'preview' profile (low-res 640x360, 15fps, ultrafast, crf 30)
- 'final' profile   (full composition resolution, 30fps, veryfast, crf 21)

Only scenes whose content-addressed SHA-256 hash changed are re-rendered;
unchanged scenes reuse cached MP4 segments directly via FFmpeg concat!
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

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


def _resolve_source_video(comp: Composition) -> Path | None:
    if not comp.source_media_id:
        return None
    hidden = {t.id for t in comp.tracks if t.hidden}
    if "trk_video" in hidden:
        return None
    for asset in comp.media_assets:
        if asset.id == comp.source_media_id and asset.kind == "video" and asset.local_path:
            p = Path(asset.local_path)
            if p.is_file():
                return p
    return None


def _render_composition_over_video(
    comp: Composition,
    source_video: Path,
    cache: RenderCacheManager,
    output_path: Path,
    *,
    tier: str,
    tw: int,
    th: int,
    fps: float,
    prof: dict[str, str],
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Composite overlays, images, shapes, graphics, and enabled captions over raw uploaded video."""
    t0 = time.time()
    st = source_video.stat()
    hidden_tracks = {t.id for t in comp.tracks if t.hidden}
    overlay_types = {
        "kinetic_title", "lower_third", "callout_card", "metric_pulse",
        "checklist_card", "product_reveal", "infographic_bar", "cinematic_caption",
        "image_overlay", "shape_overlay",
    }
    scenes = [
        s for s in comp.sorted_scenes(enabled_only=True)
        if s.track_id not in hidden_tracks and s.type in overlay_types
    ]
    subs = []
    if "trk_subtitles" not in hidden_tracks:
        subs = [c for c in comp.subtitles if c.enabled]

    hash_payload = {
        "v": 1,
        "src": str(source_video.resolve()),
        "src_size": st.st_size,
        "src_mtime": st.st_mtime_ns,
        "tw": tw, "th": th, "fps": fps, "tier": tier,
        "theme": comp.theme.model_dump(),
        "scenes": [s.model_dump() for s in scenes],
        "subs": [{"start": c.start, "end": c.end, "text": c.text} for c in subs],
    }
    vkey = "vidcomp_" + hashlib.sha256(json.dumps(hash_payload, sort_keys=True).encode("utf-8")).hexdigest()[:20]

    cached = cache.get(vkey)
    if cached is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached, output_path)
        size_mb = round((output_path.stat().st_size / (1024 * 1024)) if output_path.is_file() else 0.0, 2)
        if on_progress:
            on_progress(100.0, "Reused cached video export")
        return {
            "composition_id": comp.id,
            "quality_tier": tier,
            "resolution": f"{tw}x{th}",
            "fps": fps,
            "scenes_total": max(1, len(scenes)),
            "cache_hits": 1,
            "cache_misses": 0,
            "renderers_used": ["cache"],
            "requested_backend": comp.renderer_backend,
            "output_path": str(output_path),
            "size_mb": size_mb,
            "elapsed_sec": round(time.time() - t0, 2),
        }

    # Probe duration for progress reporting
    from processor import probe_video as _probe
    meta = _probe(source_video)
    duration = max(0.5, float(meta.get("duration") or comp.duration_sec or 1.0))
    has_audio = bool(meta.get("has_audio"))
    total_frames = max(1, int(round(duration * fps)))

    from motion_graphics import render_lower_third_overlay, render_subtitle_overlay
    from renderers.pillow_renderer import PillowRenderer, _ensure_theme_registered

    pr = PillowRenderer()
    theme_id = _ensure_theme_registered(comp.theme)
    seg_path = cache.target_path(vkey, kind="video_comp", ext=".mp4")
    seg_path.parent.mkdir(parents=True, exist_ok=True)
    transparent_canvas = Image.new("RGBA", (tw, th), (0, 0, 0, 0))

    # Static overlay caches so unchanged frames run fast on small CPUs
    scene_cache: dict[tuple[str, int], Image.Image] = {}
    sub_cache: dict[str, Image.Image] = {}

    vf = f"scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=black,fps={fps}"
    dec_cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", str(source_video),
        "-vf", vf,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    enc_cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{tw}x{th}", "-r", str(fps), "-i", "pipe:0",
    ]
    if has_audio:
        enc_cmd += ["-i", str(source_video), "-map", "0:v:0", "-map", "1:a:0?", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    enc_cmd += [
        "-c:v", "libx264", "-preset", prof["preset"], "-crf", prof["crf"],
        "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart",
        str(seg_path),
    ]

    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    frame_bytes = tw * th * 3
    idx = 0
    try:
        assert dec.stdout is not None and enc.stdin is not None
        while True:
            if cancel_event is not None and cancel_event.is_set():
                dec.kill()
                enc.kill()
                raise RuntimeError("Render cancelled by user")
            raw = dec.stdout.read(frame_bytes)
            if not raw or len(raw) < frame_bytes:
                break
            t_sec = idx / fps
            active_sc = [s for s in scenes if s.start <= t_sec <= s.end]
            active_sub = next((c for c in subs if c.start <= t_sec <= c.end), None)

            if not active_sc and active_sub is None:
                enc.stdin.write(raw)
            else:
                # Full-card scene cutaway check vs transparent overlay
                cutaway = next(
                    (s for s in reversed(active_sc) if s.type not in ("image_overlay", "shape_overlay", "lower_third")),
                    None,
                )
                if cutaway is not None:
                    span = max(0.05, cutaway.end - cutaway.start)
                    t_norm = max(0.0, min(1.0, (t_sec - cutaway.start) / span))
                    bucket = int(round(t_norm * 10))
                    ck = (cutaway.id, bucket)
                    ov = scene_cache.get(ck)
                    if ov is None:
                        ov = pr.render_scene_frame(cutaway, comp.theme, width=tw, height=th, t_norm=t_norm).convert("RGBA")
                        if len(scene_cache) > 64:
                            scene_cache.clear()
                        scene_cache[ck] = ov
                    base = ov.copy()
                else:
                    arr = np.frombuffer(raw, dtype=np.uint8).reshape((th, tw, 3))
                    base = Image.fromarray(arr, mode="RGB").convert("RGBA")

                for sc in active_sc:
                    if sc is cutaway:
                        continue
                    span = max(0.05, sc.end - sc.start)
                    t_norm = max(0.0, min(1.0, (t_sec - sc.start) / span))
                    if sc.type == "lower_third":
                        bucket = int(round(t_norm * 8))
                        ck = (sc.id, bucket)
                        ov = scene_cache.get(ck)
                        if ov is None:
                            ov = render_lower_third_overlay(
                                tw, th, theme_id, sc.headline or sc.label or "", t_norm,
                                reserve_subtitle_space=bool(subs),
                            )
                            scene_cache[ck] = ov
                        base.alpha_composite(ov)
                    elif sc.type in ("image_overlay", "shape_overlay"):
                        ck = (sc.id, 0)
                        ov = scene_cache.get(ck)
                        if ov is None:
                            ov = pr.render_scene_frame(sc, comp.theme, width=tw, height=th, t_norm=0.5, base_override=transparent_canvas)
                            scene_cache[ck] = ov
                        base.alpha_composite(ov)

                if active_sub is not None:
                    sc_img = sub_cache.get(active_sub.id)
                    if sc_img is None:
                        sc_img = render_subtitle_overlay(
                            tw, th, theme_id,
                            {"start": active_sub.start, "end": active_sub.end, "text": active_sub.text, "words": active_sub.words},
                            active_sub.start,
                            on_light_bg=(cutaway is not None),
                        )
                        if len(sub_cache) > 48:
                            sub_cache.clear()
                        sub_cache[active_sub.id] = sc_img
                    base.alpha_composite(sc_img)

                enc.stdin.write(base.convert("RGB").tobytes())

            idx += 1
            if on_progress and idx % max(1, int(fps)) == 0:
                on_progress(min(95.0, 5.0 + (idx / total_frames) * 88.0), f"Compositing frame {idx}/{total_frames}")

        enc.stdin.close()
        dec.wait(timeout=30)
        enc.wait(timeout=60)
        if enc.returncode != 0:
            err = (enc.stderr.read() if enc.stderr else b"").decode("utf-8", errors="ignore")[-400:]
            raise RuntimeError(f"Video overlay export failed: {err}")
    finally:
        if dec.poll() is None:
            dec.kill()
        if enc.poll() is None:
            enc.kill()

    cache.put(
        vkey, seg_path, kind="video_comp",
        composition_id=comp.id, renderer_backend="pillow_ffmpeg", quality_tier=tier,
        deps={"source_video": source_video.name, "scenes": len(scenes), "subs": len(subs)},
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(seg_path, output_path)
    cache.prune()
    size_mb = round((output_path.stat().st_size / (1024 * 1024)) if output_path.is_file() else 0.0, 2)
    if on_progress:
        on_progress(100.0, "Done")
    return {
        "composition_id": comp.id,
        "quality_tier": tier,
        "resolution": f"{tw}x{th}",
        "fps": fps,
        "scenes_total": max(1, len(scenes)),
        "cache_hits": 0,
        "cache_misses": 1,
        "renderers_used": ["pillow", "ffmpeg"],
        "requested_backend": comp.renderer_backend,
        "output_path": str(output_path),
        "size_mb": size_mb,
        "elapsed_sec": round(time.time() - t0, 2),
    }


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

    src_video = _resolve_source_video(comp)
    if src_video is not None:
        return _render_composition_over_video(
            comp, src_video, cache, output_path,
            tier=tier, tw=tw, th=th, fps=fps, prof=prof,
            cancel_event=cancel_event, on_progress=on_progress,
        )

    hidden_tracks = {t.id for t in comp.tracks if t.hidden}
    renderable_types = {
        "kinetic_title", "lower_third", "callout_card", "metric_pulse",
        "checklist_card", "product_reveal", "infographic_bar", "cinematic_caption",
        "image_overlay", "shape_overlay",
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
