#!/usr/bin/env python3
"""
Always-On Ubuntu VPS Short-Form Video Cutter (Zero external Python deps).
Requires only Python 3 + ffmpeg / ffprobe.

Features:
- Detects videos in incoming/ (or processes a specific --file)
- Automatically picks non-silent highlight segments via FFmpeg silencedetect
  (or uses exact --clips "start-end,start-end" passed by Antigravity CLI)
- Crops 16:9 (or any aspect ratio) cleanly into 1080x1920 9:16 vertical Shorts
- Uses CPU-friendly x264 (-preset veryfast) optimized for VPS vCPUs
- Moves original source video from incoming/ -> processed/ after rendering
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}


def run_cmd(cmd: list[str], capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=True,
        check=False,
    )


def probe_video(video_path: Path) -> dict:
    res = run_cmd([
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration,size:stream=codec_type,width,height",
        "-of", "json",
        str(video_path),
    ])
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video_path}: {res.stderr}")
    data = json.loads(res.stdout)
    duration = float(data.get("format", {}).get("duration", 0.0))
    width, height = 1920, 1080
    has_audio = False
    for s in data.get("streams", []):
        if s.get("codec_type") == "video":
            width = int(s.get("width", 1920))
            height = int(s.get("height", 1080))
        elif s.get("codec_type") == "audio":
            has_audio = True
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "has_audio": has_audio,
    }


def detect_speech_starts(video_path: Path, duration: float) -> list[float]:
    """Use FFmpeg silencedetect to find moments where speech/action resumes."""
    res = run_cmd([
        "ffmpeg",
        "-hide_banner",
        "-i", str(video_path),
        "-af", "silencedetect=noise=-30dB:d=0.7",
        "-f", "null",
        "-",
    ])
    starts = []
    for match in re.finditer(r"silence_end:\s*([0-9.]+)", res.stderr or ""):
        t = float(match.group(1))
        if 0.0 <= t < max(0.0, duration - 10.0):
            starts.append(t)
    return starts


def choose_auto_clips(
    video_path: Path,
    duration: float,
    max_clips: int = 3,
    clip_len: int = 30,
) -> list[tuple[float, float]]:
    if duration <= 5.0:
        return [(0.0, max(1.0, duration))]

    # For very short test videos, adjust clip length automatically
    effective_len = min(clip_len, max(5.0, duration / max(1, min(max_clips, int(duration // 8) or 1))))
    if duration < clip_len * 1.3:
        return [(0.0, round(min(duration, clip_len), 2))]

    num_clips = min(max_clips, max(1, int(duration // effective_len)))
    speech_starts = detect_speech_starts(video_path, duration)

    # Spread target anchors evenly across the video (skipping first/last 5%)
    usable_start = min(5.0, duration * 0.05)
    usable_end = max(usable_start + effective_len, duration - effective_len)
    if num_clips == 1:
        anchors = [usable_start]
    else:
        step = (usable_end - usable_start) / (num_clips - 1)
        anchors = [usable_start + i * step for i in range(num_clips)]

    clips: list[tuple[float, float]] = []
    for anchor in anchors:
        # Snap anchor to nearest speech resumption within +/- 8s if available
        best_start = anchor
        for s in speech_starts:
            if abs(s - anchor) <= 8.0 and (s + effective_len) <= duration:
                best_start = s
                break
        # Avoid overlapping with previous clip
        if clips and best_start < clips[-1][1] + 1.0:
            best_start = clips[-1][1] + 1.0
        end_t = min(duration, best_start + effective_len)
        if end_t - best_start >= 4.0:
            clips.append((round(best_start, 2), round(end_t, 2)))

    return clips or [(0.0, round(min(duration, clip_len), 2))]


def parse_clips_arg(clips_str: str, duration: float) -> list[tuple[float, float]]:
    clips = []
    for part in clips_str.split(","):
        part = part.strip()
        if not part or "-" not in part:
            continue
        s_str, e_str = part.split("-", 1)
        start_t = max(0.0, float(s_str.strip()))
        end_t = min(duration, float(e_str.strip()))
        if end_t > start_t + 1.0:
            clips.append((round(start_t, 2), round(end_t, 2)))
    return clips


def render_vertical_short(
    src: Path,
    dst: Path,
    start_t: float,
    end_t: float,
    has_audio: bool,
    preset: str = "veryfast",
) -> None:
    clip_duration = round(end_t - start_t, 2)
    # Scale to cover 1080x1920, then center-crop to exact 1080x1920 (9:16 vertical)
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,"
        "setsar=1"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-ss", str(start_t),
        "-i", str(src),
        "-t", str(clip_duration),
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", preset,
        "-crf", "22",
        "-pix_fmt", "yuv420p",
    ]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(dst)]

    res = run_cmd(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg render failed for {dst.name}: {res.stderr}")


def safe_move(src: Path, processed_dir: Path) -> Path:
    processed_dir.mkdir(parents=True, exist_ok=True)
    target = processed_dir / src.name
    if target.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = processed_dir / f"{src.stem}_{stamp}{src.suffix}"
    shutil.move(str(src), str(target))
    return target


def process_video(
    video_path: Path,
    shorts_root: Path,
    processed_dir: Path,
    clips_arg: str | None = None,
    max_clips: int = 3,
    clip_len: int = 30,
    preset: str = "veryfast",
    keep_source: bool = False,
) -> dict:
    t0 = time.time()
    meta = probe_video(video_path)
    duration = meta["duration"]

    if clips_arg:
        clips = parse_clips_arg(clips_arg, duration)
    else:
        clips = choose_auto_clips(video_path, duration, max_clips=max_clips, clip_len=clip_len)

    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", video_path.stem).strip("_") or "video"
    out_dir = shorts_root / safe_stem
    out_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"[cut_shorts] Processing '{video_path.name}' "
        f"({meta['width']}x{meta['height']}, {duration:.1f}s) -> {len(clips)} vertical Short(s)"
    )

    outputs = []
    for idx, (start_t, end_t) in enumerate(clips, start=1):
        out_file = out_dir / f"{safe_stem}_short_{idx:02d}.mp4"
        print(f"  -> Rendering Short #{idx}: {start_t:.1f}s - {end_t:.1f}s -> {out_file.name}")
        render_vertical_short(
            src=video_path,
            dst=out_file,
            start_t=start_t,
            end_t=end_t,
            has_audio=meta["has_audio"],
            preset=preset,
        )
        size_mb = round(out_file.stat().st_size / (1024 * 1024), 2)
        outputs.append({
            "index": idx,
            "file": str(out_file),
            "start_sec": start_t,
            "end_sec": end_t,
            "duration_sec": round(end_t - start_t, 2),
            "resolution": "1080x1920",
            "size_mb": size_mb,
        })

    moved_to = None
    if not keep_source:
        moved_path = safe_move(video_path, processed_dir)
        moved_to = str(moved_path)
        print(f"  -> Moved original video to: {moved_to}")

    elapsed = round(time.time() - t0, 2)
    manifest = {
        "source_file": video_path.name,
        "source_duration_sec": round(duration, 2),
        "source_resolution": f"{meta['width']}x{meta['height']}",
        "moved_to": moved_to,
        "rendered_at": datetime.now().isoformat(timespec="seconds"),
        "render_elapsed_sec": elapsed,
        "shorts": outputs,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"[cut_shorts] Done in {elapsed}s. Manifest saved to {manifest_path}")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-cut vertical 9:16 Shorts from incoming videos.")
    base_dir = Path(__file__).resolve().parent
    parser.add_argument("--incoming", type=Path, default=base_dir / "incoming")
    parser.add_argument("--shorts", type=Path, default=base_dir / "shorts")
    parser.add_argument("--processed", type=Path, default=base_dir / "processed")
    parser.add_argument("--file", type=Path, default=None, help="Process a single specific video file")
    parser.add_argument("--clips", type=str, default=None, help='Custom timestamps like "10-40,70-100,120-150"')
    parser.add_argument("--max-clips", type=int, default=3, help="Max shorts per video in auto mode")
    parser.add_argument("--clip-len", type=int, default=30, help="Target clip length in seconds")
    parser.add_argument("--preset", type=str, default="veryfast", help="FFmpeg x264 preset")
    parser.add_argument("--keep-source", action="store_true", help="Do not move source file to processed/")
    args = parser.parse_args()

    if args.file:
        targets = [args.file]
    else:
        if not args.incoming.exists():
            print(f"[cut_shorts] Incoming directory not found: {args.incoming}")
            return 0
        targets = sorted(
            p for p in args.incoming.iterdir()
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS
        )

    if not targets:
        print("[cut_shorts] No videos to process.")
        return 0

    for video in targets:
        process_video(
            video_path=video,
            shorts_root=args.shorts,
            processed_dir=args.processed,
            clips_arg=args.clips,
            max_clips=args.max_clips,
            clip_len=args.clip_len,
            preset=args.preset,
            keep_source=args.keep_source,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
