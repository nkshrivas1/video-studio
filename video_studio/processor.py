"""
Zero-credit FFmpeg video processor for Video Studio.

Supports:
- Formats: 9:16 (1080x1920), 16:9 (1920x1080), 1:1 (1080x1080), 4:5 (1080x1350), source
- Framing: crop (center fill), blur (blurred bg fill), pad (letterbox bars)
- Modes:
    * auto_shorts  - silence-aware highlight clipping (0 AI credits)
    * convert_full - reframe/convert entire video (0 AI credits)
    * custom_trim  - exact timestamp ranges like "0-30, 45-75" (0 AI credits)
- Optional -14 LUFS loudness normalization
- Real-time FFmpeg progress callbacks (-progress pipe:1)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from auto_editor import render_auto_edit
from motion_graphics import list_broll_categories, list_themes, resolve_styles_dir


class JobCancelledError(RuntimeError):
    """Raised when a running render is cooperatively cancelled."""

FORMAT_PRESETS: dict[str, dict] = {
    "9:16": {"label": "Vertical Shorts / Reels", "width": 1080, "height": 1920, "ratio": "9:16"},
    "16:9": {"label": "YouTube Widescreen", "width": 1920, "height": 1080, "ratio": "16:9"},
    "1:1": {"label": "Square Feed", "width": 1080, "height": 1080, "ratio": "1:1"},
    "4:5": {"label": "Portrait Feed", "width": 1080, "height": 1350, "ratio": "4:5"},
    "source": {"label": "Original Aspect Ratio", "width": None, "height": None, "ratio": "source"},
}

QUALITY_PRESETS: dict[str, dict] = {
    "fast": {"label": "Fast & Small", "preset": "veryfast", "crf": "24", "audio_bitrate": "128k"},
    "balanced": {"label": "Balanced", "preset": "veryfast", "crf": "22", "audio_bitrate": "128k"},
    "high": {"label": "High Quality", "preset": "medium", "crf": "19", "audio_bitrate": "192k"},
}

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}

ProgressCallback = Callable[[float, str], None]


@dataclass
class ProcessOptions:
    output_format: str = "16:9"
    framing: str = "crop"          # crop | blur | pad
    mode: str = "auto_edit"        # auto_edit | auto_shorts | convert_full | custom_trim
    max_clips: int = 3
    clip_len: int = 30
    custom_clips: str = ""
    normalize_audio: bool = True
    quality: str = "balanced"      # fast | balanced | high
    pad_color: str = "#11151C"
    # Auto-Edit (0 AI credits) options
    theme_id: str = "d01_braun_swiss_orange"
    headline: str = ""
    keywords: str = ""
    broll_category: str = "auto"
    include_broll: bool = True
    enable_zooms: bool = True
    enable_sfx: bool = True
    trim_silences: bool = True
    enable_subtitles: bool = False
    export_srt: bool = True
    ai_provider: str = "off"       # off | gemini | openai | auto
    edit_prompt: str = ""
    layout_style: str = "pip_corner"  # pip_corner | pip_bottom_orbit | split_50_50 | full_cutaway


def check_ffmpeg() -> dict:
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    version = None
    if ffmpeg_path:
        try:
            res = subprocess.run(
                [ffmpeg_path, "-version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                version = res.stdout.splitlines()[0].strip()
        except Exception:
            version = None
    return {
        "available": bool(ffmpeg_path and ffprobe_path),
        "ffmpeg": ffmpeg_path,
        "ffprobe": ffprobe_path,
        "version": version,
    }


def probe_video(video_path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration,size,format_name:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of", "json",
            str(video_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Could not inspect video file: {res.stderr.strip()[:400]}")

    data = json.loads(res.stdout or "{}")
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0.0)
    size_bytes = int(fmt.get("size") or video_path.stat().st_size)

    width = 0
    height = 0
    has_audio = False
    video_codec = ""
    fps = 0.0
    for s in data.get("streams", []):
        ctype = s.get("codec_type")
        if ctype == "video" and width == 0:
            width = int(s.get("width") or 0)
            height = int(s.get("height") or 0)
            video_codec = str(s.get("codec_name") or "")
            raw_fps = str(s.get("r_frame_rate") or "0/1")
            if "/" in raw_fps:
                num, den = raw_fps.split("/", 1)
                if float(den) > 0:
                    fps = round(float(num) / float(den), 2)
        elif ctype == "audio":
            has_audio = True

    if width == 0 or height == 0:
        raise RuntimeError("No valid video stream found in the uploaded file.")

    return {
        "duration": round(duration, 2),
        "size_bytes": size_bytes,
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "video_codec": video_codec,
        "fps": fps,
    }


def detect_speech_starts(video_path: Path, duration: float) -> list[float]:
    """Find non-silent resumption timestamps using zero-cost FFmpeg silencedetect."""
    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i", str(video_path),
            "-vn", "-sn", "-dn",
            "-af", "silencedetect=noise=-30dB:d=0.6",
            "-f", "null",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
        check=False,
    )
    starts: list[float] = []
    for match in re.finditer(r"silence_end:\s*([0-9.]+)", res.stderr or ""):
        t = float(match.group(1))
        if 0.0 <= t < max(0.0, duration - 5.0):
            starts.append(t)
    return starts


def parse_timestamp(token: str) -> float:
    """Accept seconds ('45', '12.5') or mm:ss / hh:mm:ss."""
    token = token.strip()
    if ":" in token:
        parts = [float(p) for p in token.split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        raise ValueError(f"Invalid timestamp: {token}")
    return float(token)


def parse_custom_clips(clips_str: str, duration: float) -> list[tuple[float, float]]:
    clips: list[tuple[float, float]] = []
    for part in clips_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" not in part:
            raise ValueError(f"Invalid clip range '{part}'. Use format like 0-30, 1:05-1:35.")
        s_str, e_str = part.split("-", 1)
        start_t = max(0.0, parse_timestamp(s_str))
        end_t = min(duration, parse_timestamp(e_str))
        if end_t <= start_t + 0.5:
            raise ValueError(f"Clip range '{part}' must be at least 0.5 seconds long inside video duration ({duration:.1f}s).")
        clips.append((round(start_t, 2), round(end_t, 2)))
    if not clips:
        raise ValueError("Enter at least one valid range, e.g. 0-30, 45-75.")
    return clips


def choose_auto_clips(
    video_path: Path,
    duration: float,
    has_audio: bool,
    max_clips: int = 3,
    clip_len: int = 30,
) -> list[tuple[float, float]]:
    if duration <= 5.0:
        return [(0.0, round(max(1.0, duration), 2))]

    max_clips = max(1, min(10, int(max_clips)))
    clip_len = max(5, min(180, int(clip_len)))

    if duration < clip_len * 1.3:
        return [(0.0, round(min(duration, clip_len), 2))]

    effective_len = min(
        float(clip_len),
        max(5.0, duration / max(1, min(max_clips, int(duration // 8) or 1))),
    )
    num_clips = min(max_clips, max(1, int(duration // effective_len)))
    speech_starts = detect_speech_starts(video_path, duration) if has_audio else []

    usable_start = min(5.0, duration * 0.05)
    usable_end = max(usable_start + effective_len, duration - effective_len)
    if num_clips == 1:
        anchors = [usable_start]
    else:
        step = (usable_end - usable_start) / (num_clips - 1)
        anchors = [usable_start + i * step for i in range(num_clips)]

    clips: list[tuple[float, float]] = []
    for anchor in anchors:
        best_start = anchor
        best_dist = 8.1
        for s in speech_starts:
            dist = abs(s - anchor)
            if dist <= 8.0 and dist < best_dist and (s + effective_len) <= duration:
                best_start = s
                best_dist = dist
        if clips and best_start < clips[-1][1] + 0.5:
            best_start = clips[-1][1] + 0.5
        end_t = min(duration, best_start + effective_len)
        if end_t - best_start >= 4.0:
            clips.append((round(best_start, 2), round(end_t, 2)))

    return clips or [(0.0, round(min(duration, clip_len), 2))]


def _normalize_hex_color(color: str) -> str:
    clean = (color or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9A-Fa-f]{6}", clean):
        return f"0x{clean}"
    return "0x11151C"


def build_filter_args(options: ProcessOptions) -> tuple[list[str], bool]:
    """
    Returns (ffmpeg filter CLI args, uses_filter_complex).
    If output_format == 'source', no video resizing filter is applied.
    """
    preset = FORMAT_PRESETS.get(options.output_format, FORMAT_PRESETS["9:16"])
    tw, th = preset["width"], preset["height"]
    if tw is None or th is None:
        return [], False

    framing = options.framing if options.framing in {"crop", "blur", "pad"} else "crop"
    if framing == "crop":
        vf = (
            f"scale={tw}:{th}:force_original_aspect_ratio=increase,"
            f"crop={tw}:{th},setsar=1"
        )
        return ["-vf", vf], False

    if framing == "pad":
        hex_bg = _normalize_hex_color(options.pad_color)
        vf = (
            f"scale={tw}:{th}:force_original_aspect_ratio=decrease,"
            f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color={hex_bg},setsar=1"
        )
        return ["-vf", vf], False

    # framing == "blur": blurred background fill + crisp centered foreground
    fc = (
        f"[0:v]scale={tw}:{th}:force_original_aspect_ratio=increase,"
        f"crop={tw}:{th},boxblur=24:2,eq=brightness=-0.06[bg];"
        f"[0:v]scale={tw}:{th}:force_original_aspect_ratio=decrease[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[vout]"
    )
    return ["-filter_complex", fc, "-map", "[vout]"], True


def _run_ffmpeg_with_progress(
    cmd: list[str],
    clip_duration: float,
    on_progress: Callable[[float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    full_cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    assert proc.stderr is not None

    denom = max(clip_duration, 0.1)
    cmd_timeout = max(30.0, float(os.environ.get("FFMPEG_CMD_TIMEOUT_SEC", "600")))
    deadline = time.monotonic() + cmd_timeout
    for line in proc.stdout:
        if time.monotonic() > deadline:
            proc.kill()
            proc.wait(timeout=3)
            raise RuntimeError(f"FFmpeg timed out after {int(cmd_timeout)}s and was killed.")
        if cancel_event is not None and cancel_event.is_set():
            proc.kill()
            proc.wait(timeout=3)
            raise JobCancelledError("Job cancelled while rendering.")
        line = line.strip()
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            raw_val = line.split("=", 1)[1].strip()
            if raw_val.isdigit():
                sec = int(raw_val) / 1_000_000.0
                if on_progress:
                    on_progress(min(0.99, max(0.0, sec / denom)))
        elif line == "progress=end" and on_progress:
            on_progress(1.0)

    stderr_out = proc.stderr.read()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"FFmpeg render failed (code {rc}): {stderr_out.strip()[-600:]}")


def render_clip(
    src: Path,
    dst: Path,
    start_t: float,
    end_t: float,
    has_audio: bool,
    options: ProcessOptions,
    on_progress: Callable[[float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    clip_duration = round(max(0.5, end_t - start_t), 2)
    q = QUALITY_PRESETS.get(options.quality, QUALITY_PRESETS["balanced"])
    filter_args, uses_fc = build_filter_args(options)

    # Zero-reencode fast path when keeping source aspect ratio and audio unchanged
    can_stream_copy = (
        options.output_format == "source"
        and not options.normalize_audio
        and options.mode == "custom_trim"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-ss", f"{start_t:.3f}",
        "-i", str(src),
        "-t", f"{clip_duration:.3f}",
    ]

    if can_stream_copy:
        cmd += ["-c", "copy", "-movflags", "+faststart", str(dst)]
    else:
        cmd += filter_args
        if has_audio and uses_fc:
            cmd += ["-map", "0:a:0?"]
        cmd += [
            "-c:v", "libx264",
            "-preset", q["preset"],
            "-crf", q["crf"],
            "-pix_fmt", "yuv420p",
        ]
        if has_audio:
            if options.normalize_audio:
                cmd += ["-af", "loudnorm=I=-14:TP=-1.0:LRA=11"]
            cmd += ["-c:a", "aac", "-b:a", q["audio_bitrate"], "-ar", "48000"]
        else:
            cmd += ["-an"]
        cmd += ["-movflags", "+faststart", str(dst)]

    _run_ffmpeg_with_progress(cmd, clip_duration, on_progress=on_progress, cancel_event=cancel_event)

    preset = FORMAT_PRESETS.get(options.output_format, FORMAT_PRESETS["9:16"])
    out_meta = probe_video(dst)
    size_bytes = dst.stat().st_size
    return {
        "filename": dst.name,
        "start_sec": start_t,
        "end_sec": end_t,
        "duration_sec": out_meta["duration"],
        "width": out_meta["width"],
        "height": out_meta["height"],
        "resolution": f"{out_meta['width']}x{out_meta['height']}",
        "format": preset["ratio"],
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "stream_copied": can_stream_copy,
    }


def process_video_job(
    source_path: Path,
    output_dir: Path,
    original_name: str,
    options: ProcessOptions,
    on_progress: ProgressCallback | None = None,
    ai_api_key: str = "",
    custom_theme: dict | None = None,
    style_prompt: str = "",
    cancel_event: threading.Event | None = None,
) -> dict:
    def report(pct: float, stage: str) -> None:
        if on_progress:
            on_progress(round(max(0.0, min(100.0, pct)), 1), stage)

    t0 = time.time()
    output_dir.mkdir(parents=True, exist_ok=True)

    report(3, "Inspecting video with ffprobe")
    meta = probe_video(source_path)
    duration = meta["duration"]

    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(original_name).stem).strip("_") or "video"
    ratio_slug = options.output_format.replace(":", "x")
    preset = FORMAT_PRESETS.get(options.output_format, FORMAT_PRESETS["16:9"])
    q = QUALITY_PRESETS.get(options.quality, QUALITY_PRESETS["balanced"])

    if options.mode == "auto_edit":
        tw = preset["width"] or (meta["width"] - meta["width"] % 2)
        th = preset["height"] or (meta["height"] - meta["height"] % 2)
        out_name = f"{safe_stem}_{ratio_slug}_edited.mp4"
        out_path = output_dir / out_name
        srt_path = output_dir / f"{safe_stem}_{ratio_slug}.srt"
        edit_summary = render_auto_edit(
            src=source_path,
            dst=out_path,
            meta=meta,
            tw=tw,
            th=th,
            framing=options.framing,
            theme_id=options.theme_id,
            headline=options.headline,
            keywords=options.keywords,
            broll_category=options.broll_category,
            include_broll=options.include_broll and options.broll_category != "none",
            enable_zooms=options.enable_zooms,
            enable_sfx=options.enable_sfx,
            trim_silences=options.trim_silences,
            normalize_audio=options.normalize_audio,
            preset=q["preset"],
            crf=q["crf"],
            audio_bitrate=q["audio_bitrate"],
            enable_subtitles=options.enable_subtitles,
            export_srt=options.export_srt or options.enable_subtitles,
            ai_provider=options.ai_provider,
            ai_api_key=ai_api_key,
            srt_path=srt_path,
            custom_theme=custom_theme,
            style_prompt=style_prompt,
            edit_prompt=options.edit_prompt,
            layout_style=options.layout_style,
            on_progress=on_progress,
            cancel_event=cancel_event,
            checkpoint_dir=output_dir / "_checkpoint",
        )
        out_meta = probe_video(out_path)
        size_bytes = out_path.stat().st_size
        elapsed = round(time.time() - t0, 2)
        report(100, "Done")
        return {
            "source_name": original_name,
            "source_meta": meta,
            "options": {
                "output_format": options.output_format,
                "framing": options.framing,
                "mode": options.mode,
                "theme_id": options.theme_id,
                "headline": options.headline,
                "keywords": options.keywords,
                "broll_category": options.broll_category,
                "include_broll": options.include_broll,
                "enable_zooms": options.enable_zooms,
                "enable_sfx": options.enable_sfx,
                "trim_silences": options.trim_silences,
                "enable_subtitles": options.enable_subtitles,
                "export_srt": options.export_srt,
                "ai_provider": options.ai_provider,
                "edit_prompt": options.edit_prompt,
                "layout_style": options.layout_style,
                "normalize_audio": options.normalize_audio,
                "quality": options.quality,
            },
            "edit_summary": edit_summary,
            "ai_credits_used": int(edit_summary.get("ai_tokens_used") or 0),
            "elapsed_sec": elapsed,
            "outputs": [
                {
                    "index": 1,
                    "filename": out_name,
                    "start_sec": 0.0,
                    "end_sec": out_meta["duration"],
                    "duration_sec": out_meta["duration"],
                    "width": out_meta["width"],
                    "height": out_meta["height"],
                    "resolution": f"{out_meta['width']}x{out_meta['height']}",
                    "format": preset["ratio"],
                    "size_bytes": size_bytes,
                    "size_mb": round(size_bytes / (1024 * 1024), 2),
                    "stream_copied": False,
                }
            ],
        }

    if options.mode == "convert_full":
        clips = [(0.0, duration)]
    elif options.mode == "custom_trim":
        clips = parse_custom_clips(options.custom_clips, duration)
    else:
        report(8, "Detecting speech segments (0 AI credits)")
        clips = choose_auto_clips(
            source_path,
            duration,
            has_audio=meta["has_audio"],
            max_clips=options.max_clips,
            clip_len=options.clip_len,
        )

    outputs: list[dict] = []
    total = len(clips)

    for idx, (start_t, end_t) in enumerate(clips, start=1):
        suffix = f"_{idx:02d}" if total > 1 or options.mode == "auto_shorts" else ""
        out_name = f"{safe_stem}_{ratio_slug}{suffix}.mp4"
        out_path = output_dir / out_name

        base_pct = 12.0 + ((idx - 1) / total) * 85.0
        span_pct = 85.0 / total
        stage_label = f"Rendering clip {idx} of {total} ({options.output_format})"

        def _clip_cb(frac: float, _base: float = base_pct, _span: float = span_pct, _label: str = stage_label) -> None:
            report(_base + frac * _span, _label)

        report(base_pct, stage_label)
        info = render_clip(
            src=source_path,
            dst=out_path,
            start_t=start_t,
            end_t=end_t,
            has_audio=meta["has_audio"],
            options=options,
            on_progress=_clip_cb,
            cancel_event=cancel_event,
        )
        info["index"] = idx
        outputs.append(info)

    elapsed = round(time.time() - t0, 2)
    report(100, "Done")
    return {
        "source_name": original_name,
        "source_meta": meta,
        "options": {
            "output_format": options.output_format,
            "framing": options.framing,
            "mode": options.mode,
            "max_clips": options.max_clips,
            "clip_len": options.clip_len,
            "custom_clips": options.custom_clips,
            "normalize_audio": options.normalize_audio,
            "quality": options.quality,
        },
        "ai_credits_used": 0,
        "elapsed_sec": elapsed,
        "outputs": outputs,
    }
