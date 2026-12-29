"""
Zero-AI-credit Smart Auto-Editor for Video Studio.

Turns raw talking-head footage into a crisp, edited video using local FFmpeg + Pillow + NumPy:
1. Adaptive silence & dead-pause removal (jump cuts with 30ms anti-pop fades)
2. Subtle alternating punch-in zooms across cuts (100% <-> 108% <-> 111%)
3. Programmatic light-theme motion-graphic cutaways & floating callout lower-thirds
   matching Styles folder used in the video/_design_recipes.json (anti-bloat rules enforced)
4. Optional B-roll cutaway from Styles folder used in the video/B rolls/
5. Smooth continuous facecam morph into circular PiP (with crisp white border & drop shadow)
   during full-screen graphic/B-roll beats — never starts with face hidden
6. Synced subtle SFX from Styles folder used in the video/sound_effects/
7. Optional -14 LUFS loudness mastering
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image, ImageFilter

from audio_director import (
    build_audio_synced_plan,
    find_retake_cuts,
    find_retake_cuts_ai,
    remap_transcript_to_segments,
    subtract_cuts_from_segments,
    transcribe_audio_local,
)
from motion_graphics import (
    build_grid_canvas,
    build_subtitle_chunks,
    create_circle_ring,
    create_circular_mask,
    ease_in_out_cubic,
    find_sfx,
    get_theme,
    hex_rgb,
    pick_broll_clip,
    register_custom_theme,
    render_graphic_frame,
    render_lower_third_overlay,
    render_subtitle_overlay,
    resolve_styles_dir,
    sanitize_title,
    write_srt_file,
)

ProgressCallback = Callable[[float, str], None]


def _ffmpeg_cmd_timeout() -> int:
    return max(30, int(os.environ.get("FFMPEG_CMD_TIMEOUT_SEC", "600")))


def _detect_mean_volume_db(video_path: Path) -> float:
    res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(video_path), "-vn", "-sn", "-dn", "-af", "volumedetect", "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=max(120, int(os.environ.get("AUDIO_SCAN_TIMEOUT_SEC", "300"))),
        check=False,
    )
    m = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", res.stderr or "")
    return float(m.group(1)) if m else -20.0


def detect_speech_segments(
    video_path: Path,
    duration: float,
    has_audio: bool,
    min_silence: float = 0.42,
    lead_pad: float = 0.12,
    tail_pad: float = 0.16,
    end_hold_pad: float = 0.55,
    last_word_end: float | None = None,
) -> list[tuple[float, float]]:
    """Return active non-silent speech intervals (start, end) with a safe natural end hold."""
    if not has_audio or duration <= 3.0:
        return [(0.0, round(duration, 3))]

    mean_db = _detect_mean_volume_db(video_path)
    threshold_db = max(-40.0, min(-26.0, round(mean_db - 14.0, 1)))

    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i", str(video_path),
            "-vn", "-sn", "-dn",
            "-af", f"silencedetect=noise={threshold_db}dB:d={min_silence:.2f}",
            "-f", "null",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=max(120, int(os.environ.get("AUDIO_SCAN_TIMEOUT_SEC", "300"))),
        check=False,
    )

    silences: list[tuple[float, float]] = []
    cur_start: float | None = None
    for line in (res.stderr or "").splitlines():
        m_start = re.search(r"silence_start:\s*([0-9.]+)", line)
        if m_start:
            cur_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m_end and cur_start is not None:
            silences.append((cur_start, min(duration, float(m_end.group(1)))))
            cur_start = None
    if cur_start is not None:
        silences.append((cur_start, duration))

    if not silences:
        return [(0.0, round(duration, 3))]

    raw_keep: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in silences:
        if s_start > cursor + 0.18:
            raw_keep.append((max(0.0, cursor - lead_pad), min(duration, s_start + tail_pad)))
        cursor = s_end
    if cursor < duration - 0.25:
        raw_keep.append((max(0.0, cursor - lead_pad), duration))

    if not raw_keep:
        return [(0.0, round(duration, 3))]

    # Merge tiny gaps & drop accidental 0.15s cough/noise blips
    merged: list[tuple[float, float]] = []
    for st, en in raw_keep:
        if en - st < 0.22:
            continue
        if merged and st - merged[-1][1] < 0.20:
            merged[-1] = (merged[-1][0], max(merged[-1][1], en))
        else:
            merged.append((round(st, 3), round(en, 3)))

    # Guardrail: keep at least 35% of original if threshold was too aggressive
    kept_total = sum(en - st for st, en in merged)
    if not merged or kept_total < min(2.0, duration * 0.35):
        return [(0.0, round(duration, 3))]

    # Guarantee the ending never clips the speaker's final word or feels abrupt
    safe_end = merged[-1][1] + (end_hold_pad - tail_pad)
    if last_word_end is not None:
        safe_end = max(safe_end, last_word_end + end_hold_pad)
    merged[-1] = (merged[-1][0], round(min(duration, safe_end), 3))
    return merged


def _build_base_edited_cut_chunked(
    src: Path,
    dst: Path,
    segments: list[tuple[float, float]],
    tw: int,
    th: int,
    fps: float,
    has_audio: bool,
    enable_zooms: bool,
    preset: str,
    crf: str,
    framing: str = "crop",
) -> tuple[list[float], float]:
    """
    Flat-RAM chunked segment cut renderer for long videos / many cuts / small EC2 instances.
    Renders each speech segment individually with 35ms anti-pop audio fades, then concatenates
    via zero-reencode FFmpeg concat (-c copy). Memory stays bounded regardless of cut count!
    """
    zoom_cycle = [1.0, 1.06, 1.0, 1.07]
    cut_times: list[float] = []
    running_dur = 0.0
    prev_z = 1.0
    seg_files: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="vs_segs_") as seg_dir_str:
        seg_dir = Path(seg_dir_str)
        for idx, (st, en) in enumerate(segments):
            seg_dur = max(0.25, en - st)
            if enable_zooms and seg_dur >= 1.9:
                z = zoom_cycle[idx % len(zoom_cycle)]
                prev_z = z
            else:
                z = prev_z

            seg_out = seg_dir / f"seg_{idx:04d}.mp4"
            if framing == "blur":
                zw, zh = int(round(tw * z)), int(round(th * z))
                fc = (
                    f"[0:v]fps={fps:.2f},format=yuv420p,split=2[bv][fv];"
                    f"[bv]scale={tw}:{th}:force_original_aspect_ratio=increase,"
                    f"crop={tw}:{th},boxblur=22:2,eq=brightness=-0.06[bg];"
                    f"[fv]scale={zw}:{zh}:force_original_aspect_ratio=decrease[fg];"
                    f"[bg][fg]overlay=(W-w)/2:(H-h)/2,crop={tw}:{th}:(iw-{tw})/2:(ih-{th})/2,setsar=1,settb=AVTB[vout]"
                )
                v_args = ["-filter_complex", fc, "-map", "[vout]"]
                if has_audio:
                    fade_d = round(min(0.035, seg_dur * 0.2), 3)
                    fade_out_st = max(0.0, round(seg_dur - fade_d, 3))
                    v_args += [
                        "-map", "0:a:0?",
                        "-af", f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,afade=t=in:st=0:d={fade_d:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}",
                    ]
            elif framing == "pad":
                vf = (
                    f"fps={fps:.2f},format=yuv420p,scale={tw}:{th}:force_original_aspect_ratio=decrease,"
                    f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=0x11151C,setsar=1,settb=AVTB"
                )
                v_args = ["-vf", vf]
                if has_audio:
                    fade_d = round(min(0.035, seg_dur * 0.2), 3)
                    fade_out_st = max(0.0, round(seg_dur - fade_d, 3))
                    v_args += ["-af", f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,afade=t=in:st=0:d={fade_d:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}"]
            else:
                sw = max(tw, int(round(tw * z / 2) * 2))
                sh = max(th, int(round(th * z / 2) * 2))
                y_off = int((sh - th) * 0.30)
                vf = (
                    f"fps={fps:.2f},format=yuv420p,scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                    f"crop={tw}:{th}:(iw-{tw})/2:{y_off},setsar=1,settb=AVTB"
                )
                v_args = ["-vf", vf]
                if has_audio:
                    fade_d = round(min(0.035, seg_dur * 0.2), 3)
                    fade_out_st = max(0.0, round(seg_dur - fade_d, 3))
                    v_args += ["-af", f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,afade=t=in:st=0:d={fade_d:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}"]

            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{st:.3f}", "-i", str(src), "-t", f"{seg_dur:.3f}",
                "-threads", "2",
            ] + v_args
            if has_audio:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
            else:
                cmd += ["-an"]
            cmd += [
                "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
                "-video_track_timescale", "15360",
                str(seg_out),
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=_ffmpeg_cmd_timeout(), check=False)
            if res.returncode != 0:
                reason = res.stderr.strip()[-500:]
                if res.returncode == -9:
                    reason = "killed by OS (out of memory / SIGKILL)"
                raise RuntimeError(f"Chunked cut segment {idx+1}/{len(segments)} failed (rc={res.returncode}): {reason}")

            seg_files.append(seg_out)
            if idx > 0:
                cut_times.append(round(running_dur, 3))
            running_dur += seg_dur

        list_path = seg_dir / "concat.txt"
        lines = []
        for sf in seg_files:
            escaped = str(sf.resolve()).replace("'", "'\\''")
            lines.append(f"file '{escaped}'\n")
        list_path.write_text("".join(lines), encoding="utf-8")

        concat_cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-c", "copy", "-movflags", "+faststart", str(dst),
        ]
        c_res = subprocess.run(concat_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=_ffmpeg_cmd_timeout(), check=False)
        if c_res.returncode != 0:
            reason = c_res.stderr.strip()[-500:]
            if c_res.returncode == -9:
                reason = "killed by OS (out of memory / SIGKILL)"
            raise RuntimeError(f"Chunked cut concat failed (rc={c_res.returncode}): {reason}")

    return cut_times, round(running_dur, 3)


def _build_base_edited_cut(
    src: Path,
    dst: Path,
    segments: list[tuple[float, float]],
    tw: int,
    th: int,
    fps: float,
    has_audio: bool,
    enable_zooms: bool,
    preset: str,
    crf: str,
    framing: str = "crop",
) -> tuple[list[float], float]:
    """
    Build the tightened, jump-cut-zoomed base video with smooth transitions.
    - Uses overlapping xfade + equal-power acrossfade for short clips (<= 8 segments).
    - Automatically switches to flat-RAM chunked segment rendering for > 8 segments
      (or if xfade hits SIGKILL/OOM) so small EC2 servers never run out of RAM!
    """
    max_xfade_segs = max(2, int(os.environ.get("MAX_XFADE_SEGMENTS", "8")))
    if len(segments) > max_xfade_segs:
        return _build_base_edited_cut_chunked(
            src, dst, segments, tw, th, fps, has_audio, enable_zooms, preset, crf, framing=framing
        )

    zoom_cycle = [1.0, 1.06, 1.0, 1.07]
    fc_parts: list[str] = []
    cut_times: list[float] = []
    seg_durs: list[float] = []
    prev_z = 1.0

    for idx, (st, en) in enumerate(segments):
        seg_dur = max(0.25, en - st)
        seg_durs.append(seg_dur)
        # Only alternate subtle zoom on longer segments to avoid choppy rapid zooming
        if enable_zooms and seg_dur >= 1.9:
            z = zoom_cycle[idx % len(zoom_cycle)]
            prev_z = z
        else:
            z = prev_z

        if framing == "blur":
            zw, zh = int(round(tw * z)), int(round(th * z))
            fc_parts.append(
                f"[0:v]trim={st:.3f}:{en:.3f},setpts=PTS-STARTPTS,"
                f"fps={fps:.2f},format=yuv420p,split=2[bv{idx}][fv{idx}];"
                f"[bv{idx}]scale={tw}:{th}:force_original_aspect_ratio=increase,"
                f"crop={tw}:{th},boxblur=22:2,eq=brightness=-0.06[bg{idx}];"
                f"[fv{idx}]scale={zw}:{zh}:force_original_aspect_ratio=decrease[fg{idx}];"
                f"[bg{idx}][fg{idx}]overlay=(W-w)/2:(H-h)/2,crop={tw}:{th}:(iw-{tw})/2:(ih-{th})/2,setsar=1,settb=AVTB[v{idx}]"
            )
        elif framing == "pad":
            fc_parts.append(
                f"[0:v]trim={st:.3f}:{en:.3f},setpts=PTS-STARTPTS,"
                f"fps={fps:.2f},format=yuv420p,scale={tw}:{th}:force_original_aspect_ratio=decrease,"
                f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=0x11151C,setsar=1,settb=AVTB[v{idx}]"
            )
        else:
            sw = max(tw, int(round(tw * z / 2) * 2))
            sh = max(th, int(round(th * z / 2) * 2))
            y_off = int((sh - th) * 0.30)
            fc_parts.append(
                f"[0:v]trim={st:.3f}:{en:.3f},setpts=PTS-STARTPTS,"
                f"fps={fps:.2f},format=yuv420p,scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                f"crop={tw}:{th}:(iw-{tw})/2:{y_off},setsar=1,settb=AVTB[v{idx}]"
            )

        if has_audio:
            fc_parts.append(
                f"[0:a]atrim={st:.3f}:{en:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]"
            )

    n = len(segments)
    if n == 1:
        fc_parts.append("[v0]null[vout]")
        if has_audio:
            fc_parts.append("[a0]anull[aout]")
        running_dur = seg_durs[0]
    else:
        # Smooth overlapping micro-crossfades: video xfade (0.09s) + equal-power audio acrossfade (0.09s)
        # Eliminates jarring jump pops and zero-volume dips between cuts!
        xf_base = 0.09
        running_dur = seg_durs[0]
        cur_v = "v0"
        cur_a = "a0"
        for i in range(1, n):
            xf = round(min(xf_base, seg_durs[i - 1] * 0.25, seg_durs[i] * 0.25), 3)
            xf = max(0.03, xf)
            offset = max(0.0, running_dur - xf)
            cut_times.append(round(offset, 3))
            next_v = "vout" if i == n - 1 else f"vx{i}"
            fc_parts.append(f"[{cur_v}][v{i}]xfade=transition=fade:duration={xf:.3f}:offset={offset:.3f}[{next_v}]")
            cur_v = next_v
            if has_audio:
                next_a = "aout" if i == n - 1 else f"ax{i}"
                fc_parts.append(f"[{cur_a}][a{i}]acrossfade=d={xf:.3f}:c1=qsin:c2=qsin[{next_a}]")
                cur_a = next_a
            running_dur = offset + seg_durs[i]

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-filter_complex", ";".join(fc_parts),
        "-map", "[vout]",
    ]
    if has_audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += [
        "-threads", "2",
        "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
        str(dst),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=_ffmpeg_cmd_timeout(), check=False)
    if res.returncode != 0:
        if res.returncode == -9 or len(segments) > 1:
            print(
                f"[auto_editor] xfade cut failed (rc={res.returncode}), falling back to low-memory chunked cut.",
                flush=True,
            )
            return _build_base_edited_cut_chunked(
                src, dst, segments, tw, th, fps, has_audio, enable_zooms, preset, crf, framing=framing
            )
        reason = res.stderr.strip()[-600:]
        if res.returncode == -9:
            reason = "killed by OS (out of memory / SIGKILL)"
        raise RuntimeError(f"Base jump-cut render failed (rc={res.returncode}): {reason}")
    return cut_times, round(running_dur, 3)


def _build_edit_plan(
    duration: float,
    orig_duration: float,
    headline: str,
    keywords_raw: str,
    include_broll: bool,
    broll_available: bool,
    segments_count: int,
) -> list[dict]:
    """
    Create a balanced, restrained visual timeline honoring CWH anti-bloat rules:
    - ALWAYS starts with creator's facecam at t = 0.0s (first beat >= 1.2s in)
    - Uses circular PiP during full-screen motion graphic / B-roll cutaways
    - Adds minimal floating lower-third callouts for user keywords
    """
    events: list[dict] = []
    if duration < 3.5:
        return events

    clean_headline = sanitize_title(headline)
    keywords = [sanitize_title(k) for k in (keywords_raw or "").split(",") if sanitize_title(k)]
    saved_sec = max(0.0, round(orig_duration - duration, 1))
    saved_pct = int(round((saved_sec / max(orig_duration, 0.1)) * 100))

    # 1. Primary full-screen motion graphic cutaway with circular PiP (every phrase shown once)
    mg_start = round(max(2.2, min(duration * 0.24, 4.8)), 2)
    mg_dur = round(min(4.2, max(2.8, duration * 0.22)), 2)
    if mg_start + mg_dur < duration - 0.8:
        mg_headline = clean_headline or (keywords[0] if keywords else "Tighter Pacing")
        if saved_sec >= 1.5 and not clean_headline and not keywords:
            events.append({
                "kind": "pip_graphic",
                "variant": "metric_pulse",
                "start": mg_start,
                "end": round(mg_start + mg_dur, 2),
                "headline": f"{saved_sec:.1f}s dead silence trimmed ({segments_count} cuts)",
                "metric_text": f"-{saved_pct}%",
                "progress_val": max(0.18, min(0.95, saved_pct / 100.0)),
                "pip_side": "right",
            })
        else:
            events.append({
                "kind": "pip_graphic",
                "variant": "kinetic_title" if clean_headline else "callout_card",
                "start": mg_start,
                "end": round(mg_start + mg_dur, 2),
                "headline": mg_headline,
                "metric_text": "",
                "progress_val": 0.75,
                "pip_side": "right",
            })

    # 2. Optional subtle lower-third for saved silence stat if user provided a custom headline
    if clean_headline and saved_sec >= 1.5 and duration >= 5.5 and mg_start >= 3.2:
        events.append({
            "kind": "lower_third",
            "start": 0.8,
            "end": round(min(mg_start - 0.4, 3.3), 2),
            "text": f"-{saved_pct}% Dead Silence",
        })

    # 3. Secondary B-roll cutaway with circular PiP (on opposite corner for visual variety)
    if include_broll and broll_available and duration >= 11.5:
        br_start = round(max(mg_start + mg_dur + 2.0, duration * 0.58), 2)
        br_dur = round(min(3.8, max(2.5, duration * 0.19)), 2)
        if br_start + br_dur < duration - 1.1:
            events.append({
                "kind": "pip_broll",
                "start": br_start,
                "end": round(br_start + br_dur, 2),
                "pip_side": "left",
            })

    # 4. Extra keyword floating callouts (avoid overlapping PiP windows)
    extra_kws = keywords[1:] if (keywords and not clean_headline) else keywords
    if extra_kws and duration >= 9.0:
        occupied = [(e["start"] - 0.3, e["end"] + 0.3) for e in events]
        slots = [duration * 0.48, duration * 0.79, duration * 0.15]
        for kw, anchor in zip(extra_kws[:3], slots):
            s = max(0.8, min(duration - 3.0, anchor))
            e = min(duration - 0.5, s + 2.6)
            if any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied):
                continue
            events.append({
                "kind": "lower_third",
                "start": round(s, 2),
                "end": round(e, 2),
                "text": kw,
            })
            occupied.append((s - 0.3, e + 0.3))

    # 5. Subtle closing card callout if video didn't get a second cutaway
    has_second = any(e["kind"] == "pip_broll" for e in events)
    if not has_second and duration >= 10.5 and not extra_kws:
        c_start = round(duration * 0.66, 2)
        c_end = round(min(duration - 1.1, c_start + 3.4), 2)
        if c_start > mg_start + mg_dur + 1.4 and c_end - c_start >= 2.2:
            events.append({
                "kind": "pip_graphic",
                "variant": "callout_card",
                "start": c_start,
                "end": c_end,
                "headline": clean_headline or "Ready to Publish",
                "metric_text": "",
                "progress_val": 0.9,
                "pip_side": "left",
            })

    events.sort(key=lambda e: e["start"])
    return events


def _open_raw_reader(path: Path, w: int, h: int, fps: float, start_sec: float = 0.0, already_sized: bool = False) -> subprocess.Popen:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "2"]
    if start_sec > 0:
        cmd += ["-ss", f"{start_sec:.3f}"]
    cmd += ["-i", str(path)]
    if not already_sized:
        cmd += ["-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps:.2f},setsar=1"]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def _open_raw_writer(path: Path, w: int, h: int, fps: float, preset: str, crf: str) -> subprocess.Popen:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", f"{fps:.2f}",
        "-i", "pipe:0",
        "-threads", "2",
        "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
        str(path),
    ]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)


def _crop_rgba_overlay(ov_pil: Image.Image) -> tuple[np.ndarray, int, int] | None:
    """Extract only the non-transparent bounding box of an RGBA overlay (saves ~90% blend work & RAM)."""
    bbox = ov_pil.getbbox()
    if not bbox:
        return None
    x1, y1, x2, y2 = bbox
    crop = np.asarray(ov_pil.crop(bbox), dtype=np.uint8)
    return crop, x1, y1


def _blend_rgba_bbox(dst_rgb: np.ndarray, patch: tuple[np.ndarray, int, int] | None) -> np.ndarray:
    """Alpha-composite a compact RGBA patch directly onto dst_rgb without full-frame PIL copies."""
    if patch is None:
        return dst_rgb
    rgba, x1, y1 = patch
    ph, pw = rgba.shape[:2]
    dh, dw = dst_rgb.shape[:2]
    y2 = min(dh, y1 + ph)
    x2 = min(dw, x1 + pw)
    if x2 <= x1 or y2 <= y1:
        return dst_rgb
    out = dst_rgb.copy() if not dst_rgb.flags.writeable else dst_rgb
    sub = rgba[: y2 - y1, : x2 - x1]
    alpha = sub[:, :, 3:4].astype(np.float32) * (1.0 / 255.0)
    fg = sub[:, :, :3].astype(np.float32)
    bg = out[y1:y2, x1:x2].astype(np.float32)
    out[y1:y2, x1:x2] = (fg * alpha + bg * (1.0 - alpha)).astype(np.uint8)
    return out


def _composite_pip_frame(
    bg_rgb: np.ndarray,
    cam_rgb: np.ndarray,
    mask_2d: np.ndarray,
    ring_rgba: Image.Image,
    pip_size: int,
    target_cx: float,
    target_cy: float,
    morph: float,
    flip_h: bool,
) -> np.ndarray:
    """
    Smoothly morph full-screen camera frame into a floating circular corner PiP over bg_rgb.
    morph=0.0 -> full-screen camera, morph=1.0 -> settled circular corner PiP.
    """
    h, w = bg_rgb.shape[:2]
    m = ease_in_out_cubic(morph)
    if m <= 0.002:
        return cam_rgb

    # Smoothly tighten face-centered square crop as camera morphs into circular PiP
    base_sq = min(w, h)
    sq = int(round(base_sq * (1.0 - 0.26 * m)))
    x0 = (w - sq) // 2
    y0 = max(0, int((h - sq) * (0.20 + 0.08 * m)))
    cam_sq = cam_rgb[y0:y0 + sq, x0:x0 + sq]

    if m >= 0.998:
        out = bg_rgb.copy()
        pil_sq = Image.fromarray(cam_sq)
        if flip_h:
            pil_sq = pil_sq.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        pil_sq = pil_sq.resize((pip_size, pip_size), resample=Image.Resampling.BILINEAR)
        sq_arr = np.asarray(pil_sq, dtype=np.float32)

        px = int(round(target_cx - pip_size / 2))
        py = int(round(target_cy - pip_size / 2))
        px = max(0, min(w - pip_size, px))
        py = max(0, min(h - pip_size, py))

        # Paste ring shadow + border first onto a region
        pil_out = Image.fromarray(out).convert("RGBA")
        rw, rh = ring_rgba.size
        pad = (rw - pip_size) // 2
        pil_out.alpha_composite(ring_rgba, dest=(px - pad, py - pad))
        comp = np.asarray(pil_out.convert("RGB"), dtype=np.float32)

        region = comp[py:py + pip_size, px:px + pip_size]
        alpha = mask_2d[..., None]
        comp[py:py + pip_size, px:px + pip_size] = sq_arr * alpha + region * (1.0 - alpha)
        return np.clip(comp, 0, 255).astype(np.uint8)

    # Mid-transition morph: smoothly interpolate scale, center position, and opacity/mask
    cur_size = int(round(max(pip_size, sq + (pip_size - sq) * m)))
    cur_cx = (w / 2.0) + (target_cx - w / 2.0) * m
    cur_cy = (h / 2.0) + (target_cy - h / 2.0) * m

    pil_cam = Image.fromarray(cam_sq)
    # Apply horizontal flip only once mostly morphed into corner PiP so full screen stays unflipped
    if flip_h and m > 0.55:
        pil_cam = pil_cam.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    pil_cam = pil_cam.resize((cur_size, cur_size), resample=Image.Resampling.BILINEAR)
    # Subtle motion-blur smear during mid-morph for a fluid whip-transition feel
    speed_weight = 4.0 * m * (1.0 - m)
    if speed_weight > 0.35:
        pil_cam = pil_cam.filter(ImageFilter.GaussianBlur(radius=round(speed_weight * 3.5, 1)))

    # Blend circularity smoothly from full frame -> crisp circle
    if m > 0.25:
        cur_mask = create_circular_mask(cur_size)
        blend_r = min(1.0, (m - 0.25) / 0.55)
        eff_mask = (1.0 - blend_r) + blend_r * cur_mask
    else:
        eff_mask = np.ones((cur_size, cur_size), dtype=np.float32)

    out = bg_rgb.astype(np.float32).copy()
    cam_arr = np.asarray(pil_cam, dtype=np.float32)

    # Compute intersection bounds with output canvas
    dx1 = int(round(cur_cx - cur_size / 2))
    dy1 = int(round(cur_cy - cur_size / 2))
    dx2 = dx1 + cur_size
    dy2 = dy1 + cur_size

    cx1, cy1 = max(0, dx1), max(0, dy1)
    cx2, cy2 = min(w, dx2), min(h, dy2)
    if cx2 > cx1 and cy2 > cy1:
        sx1, sy1 = cx1 - dx1, cy1 - dy1
        sx2, sy2 = sx1 + (cx2 - cx1), sy1 + (cy2 - cy1)
        alpha = eff_mask[sy1:sy2, sx1:sx2, None]
        out[cy1:cy2, cx1:cx2] = cam_arr[sy1:sy2, sx1:sx2] * alpha + out[cy1:cy2, cx1:cx2] * (1.0 - alpha)

    return np.clip(out, 0, 255).astype(np.uint8)


def _crop_cover_rgb(src_rgb: np.ndarray, dst_w: int, dst_h: int, y_bias: float = 0.5) -> np.ndarray:
    """Resize src_rgb to exact (dst_w, dst_h) using center/face-biased cover crop (zero stretch)."""
    sh, sw = src_rgb.shape[:2]
    if sh == dst_h and sw == dst_w:
        return src_rgb
    scale = max(dst_w / max(1, sw), dst_h / max(1, sh))
    nw = max(dst_w, int(round(sw * scale)))
    nh = max(dst_h, int(round(sh * scale)))
    resized = Image.fromarray(src_rgb).resize((nw, nh), resample=Image.Resampling.BILINEAR)
    x0 = max(0, (nw - dst_w) // 2)
    y0 = max(0, min(nh - dst_h, int(round((nh - dst_h) * y_bias))))
    return np.asarray(resized.crop((x0, y0, x0 + dst_w, y0 + dst_h)), dtype=np.uint8)


def _composite_split_50_50_frame(
    bg_rgb: np.ndarray,
    cam_rgb: np.ndarray,
    morph: float,
    accent_rgb: tuple[int, int, int],
) -> np.ndarray:
    """
    50:50 vertical split layout:
    - Top half: motion graphic card or B-roll cutaway.
    - Bottom half: talking-head speaker (face-centered crop).
    Smoothly slides in/out as morph moves between 0.0 and 1.0.
    """
    h, w = cam_rgb.shape[:2]
    m = ease_in_out_cubic(morph)
    if m <= 0.002:
        return cam_rgb

    mid_y = h // 2
    top_h = mid_y
    bot_h = h - mid_y
    divider = max(4, min(8, h // 220))

    if bg_rgb.shape[0] == top_h and bg_rgb.shape[1] == w:
        top_img = bg_rgb
    else:
        top_img = _crop_cover_rgb(bg_rgb, w, top_h, y_bias=0.5)
    bot_img = _crop_cover_rgb(cam_rgb, w, bot_h, y_bias=0.22)

    target = np.empty((h, w, 3), dtype=np.uint8)
    target[:top_h, :, :] = top_img
    target[top_h:, :, :] = bot_img
    # Crisp accent divider bar centered on the split line
    dy1 = max(0, mid_y - divider // 2)
    dy2 = min(h, dy1 + divider)
    target[dy1:dy2, :, 0] = accent_rgb[0]
    target[dy1:dy2, :, 1] = accent_rgb[1]
    target[dy1:dy2, :, 2] = accent_rgb[2]

    if m >= 0.998:
        return target

    # Smooth slide transition: top graphic slides down from above while speaker eases onto bottom half
    out = cam_rgb.copy()
    reveal_h = max(1, int(round(top_h * m)))
    out[:reveal_h, :, :] = top_img[top_h - reveal_h:, :, :]
    # Cross-fade bottom half into face-centered crop
    bot_blend = out[top_h:, :, :].astype(np.float32) * (1.0 - m) + bot_img.astype(np.float32) * m
    out[top_h:, :, :] = np.clip(bot_blend, 0, 255).astype(np.uint8)
    d_y = max(0, min(h - divider, reveal_h - divider // 2))
    out[d_y:d_y + divider, :, 0] = accent_rgb[0]
    out[d_y:d_y + divider, :, 1] = accent_rgb[1]
    out[d_y:d_y + divider, :, 2] = accent_rgb[2]
    return out


def _composite_full_cutaway_frame(
    bg_rgb: np.ndarray,
    cam_rgb: np.ndarray,
    morph: float,
) -> np.ndarray:
    """Clean full-screen cutaway cross-fade with zero PiP bubble."""
    m = ease_in_out_cubic(morph)
    if m <= 0.002:
        return cam_rgb
    if m >= 0.998:
        return bg_rgb
    blended = cam_rgb.astype(np.float32) * (1.0 - m) + bg_rgb.astype(np.float32) * m
    return np.clip(blended, 0, 255).astype(np.uint8)


def _apply_event_layout(
    *,
    layout_style: str,
    bg_rgb: np.ndarray,
    cam_rgb: np.ndarray,
    mask_2d: np.ndarray,
    ring_rgba: Image.Image,
    pip_size: int,
    pip_centers: dict[str, tuple[float, float]],
    pip_side: str,
    event_idx: int,
    t_norm: float,
    morph: float,
    accent_rgb: tuple[int, int, int],
) -> np.ndarray:
    if layout_style == "split_50_50":
        return _composite_split_50_50_frame(bg_rgb, cam_rgb, morph, accent_rgb)
    if layout_style == "full_cutaway":
        return _composite_full_cutaway_frame(bg_rgb, cam_rgb, morph)
    if layout_style == "pip_bottom_orbit":
        h, w = bg_rgb.shape[:2]
        half_p = pip_size / 2.0
        min_x = max(half_p + 18, w * 0.22)
        max_x = min(w - half_p - 18, w * 0.78)
        phase = max(0.0, min(1.0, t_norm))
        glide = 0.5 - 0.5 * math.cos(math.pi * phase)
        if event_idx % 2 == 1:
            glide = 1.0 - glide
        cx = min_x + (max_x - min_x) * glide
        base_cy = h - max(half_p + 20, h * 0.08 + half_p)
        cy = base_cy + math.sin(phase * math.pi * 2.0) * min(10.0, h * 0.008)
        return _composite_pip_frame(
            bg_rgb=bg_rgb, cam_rgb=cam_rgb, mask_2d=mask_2d, ring_rgba=ring_rgba,
            pip_size=pip_size, target_cx=cx, target_cy=cy, morph=morph, flip_h=False,
        )
    cx, cy = pip_centers.get(pip_side, pip_centers["right"])
    return _composite_pip_frame(
        bg_rgb=bg_rgb, cam_rgb=cam_rgb, mask_2d=mask_2d, ring_rgba=ring_rgba,
        pip_size=pip_size, target_cx=cx, target_cy=cy, morph=morph, flip_h=False,
    )


def _mix_audio_with_sfx(
    base_video: Path,
    edited_video_only: Path,
    dst: Path,
    has_audio: bool,
    sfx_events: list[tuple[float, Path, float]],
    normalize_audio: bool,
    audio_bitrate: str,
) -> None:
    """Mux edited video stream with original tightened audio + synced subtle SFX + optional -14 LUFS."""
    if not has_audio and not sfx_events:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(edited_video_only), "-c", "copy", "-movflags", "+faststart", str(dst),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Final mux failed: {res.stderr.strip()[-500:]}")
        return

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(edited_video_only)]
    input_idx = 1
    audio_labels: list[str] = []
    fc_parts: list[str] = []

    if has_audio:
        cmd += ["-i", str(base_video)]
        fc_parts.append(f"[{input_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]")
        audio_labels.append("[voice]")
        input_idx += 1

    # Add up to 60 SFX cues so longer videos stay scored from start to finish
    for s_i, (t_sec, sfx_path, vol_db) in enumerate(sfx_events[:60]):
        cmd += ["-i", str(sfx_path)]
        delay_ms = max(0, int(round(t_sec * 1000)))
        gain = 10.0 ** (vol_db / 20.0)
        lbl = f"[sfx{s_i}]"
        fc_parts.append(
            f"[{input_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={gain:.4f},adelay={delay_ms}|{delay_ms}{lbl}"
        )
        audio_labels.append(lbl)
        input_idx += 1

    if len(audio_labels) == 1:
        tail_in = audio_labels[0]
        if normalize_audio:
            fc_parts.append(f"{tail_in}loudnorm=I=-14:TP=-1.0:LRA=11[aout]")
        else:
            fc_parts.append(f"{tail_in}anull[aout]")
    else:
        mix_str = "".join(audio_labels)
        fc_parts.append(f"{mix_str}amix=inputs={len(audio_labels)}:duration=first:normalize=0[amixout]")
        if normalize_audio:
            fc_parts.append("[amixout]loudnorm=I=-14:TP=-1.0:LRA=11[aout]")
        else:
            fc_parts.append("[amixout]alimiter=limit=0.95[aout]")

    cmd += [
        "-filter_complex", ";".join(fc_parts),
        "-map", "0:v:0",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000",
        "-movflags", "+faststart",
        str(dst),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=_ffmpeg_cmd_timeout(), check=False)
    if res.returncode != 0:
        raise RuntimeError(f"Audio/SFX mix failed: {res.stderr.strip()[-600:]}")


def render_auto_edit(
    src: Path,
    dst: Path,
    meta: dict,
    *,
    tw: int,
    th: int,
    framing: str,
    theme_id: str,
    headline: str,
    keywords: str,
    broll_category: str,
    include_broll: bool,
    enable_zooms: bool,
    enable_sfx: bool,
    trim_silences: bool,
    normalize_audio: bool,
    preset: str,
    crf: str,
    audio_bitrate: str,
    enable_subtitles: bool = False,
    export_srt: bool = False,
    ai_provider: str = "off",
    ai_api_key: str = "",
    srt_path: Path | None = None,
    custom_theme: dict | None = None,
    style_prompt: str = "",
    edit_prompt: str = "",
    layout_style: str = "pip_corner",
    on_progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    checkpoint_dir: Path | None = None,
) -> dict:
    def report(pct: float, stage: str) -> None:
        if on_progress:
            on_progress(round(max(0.0, min(100.0, pct)), 1), stage)

    def _load_ckpt(name: str) -> dict | None:
        if not checkpoint_dir:
            return None
        p = checkpoint_dir / name
        if not p.is_file():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _save_ckpt(name: str, payload: dict) -> None:
        if not checkpoint_dir:
            return
        try:
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            tmp_p = checkpoint_dir / f".{name}.tmp"
            tmp_p.write_text(json.dumps(payload), encoding="utf-8")
            tmp_p.replace(checkpoint_dir / name)
        except Exception as exc:
            print(f"[auto_editor] Checkpoint save warning ({name}): {exc}", flush=True)

    t0 = time.time()
    resumed_stages: list[str] = []
    if custom_theme:
        register_custom_theme(theme_id, custom_theme)
    styles_dir = resolve_styles_dir()
    orig_dur = float(meta["duration"])
    has_audio = bool(meta["has_audio"])
    fps = 30.0

    # Honor simple local prompt directives (e.g. "no zooms" / "no b-roll")
    combined_p = f"{style_prompt or ''} {edit_prompt or ''}".lower()
    if any(k in combined_p for k in ("no zoom", "no zooms", "static camera")):
        enable_zooms = False
    if any(k in combined_p for k in ("no b-roll", "no broll", "graphics only", "without b-roll")):
        include_broll = False

    # 1. Transcribe ORIGINAL audio locally FIRST (0 AI credits) + optional AI retake check
    #    Checkpointed so Resume NEVER re-runs Whisper or re-spends AI retake credits!
    orig_transcript: dict = {"language": "", "segments": [], "full_text": ""}
    retake_cuts: list[dict] = []
    last_word_end: float | None = None
    total_ai_tokens = 0
    ai_meta = {"used": False, "provider": "local", "model": "", "tokens": 0}

    ckpt1 = _load_ckpt("stage1_transcript.json")
    if ckpt1 is not None:
        orig_transcript = ckpt1.get("orig_transcript") or orig_transcript
        retake_cuts = list(ckpt1.get("retake_cuts") or [])
        last_word_end = ckpt1.get("last_word_end")
        total_ai_tokens = int(ckpt1.get("total_ai_tokens") or 0)
        ai_meta = ckpt1.get("ai_meta") or ai_meta
        resumed_stages.append("transcript")
        report(15, f"Resumed transcript & retakes from checkpoint ({len(retake_cuts)} cut, 0 extra AI credits)")
    elif has_audio:
        try:
            orig_transcript = transcribe_audio_local(
                src,
                on_status=lambda msg: report(8, msg),
            )
            if orig_transcript.get("segments"):
                last_word_end = max(float(s["end"]) for s in orig_transcript["segments"])
                retake_cuts = find_retake_cuts(orig_transcript)
                if ai_provider != "off":
                    report(12, "Checking semantic retakes with AI")
                    ai_cuts, r_tokens, r_model, r_err = find_retake_cuts_ai(
                        orig_transcript, ai_provider, ai_api_key, edit_prompt=edit_prompt
                    )
                    total_ai_tokens += r_tokens
                    if ai_cuts:
                        retake_cuts.extend(ai_cuts)
                        retake_cuts.sort(key=lambda c: c["start"])
                    if r_model:
                        ai_meta = {"used": True, "provider": "gemini" if "gemini" in r_model else "openai", "model": r_model, "tokens": total_ai_tokens}
                        report(14, f"AI retakes checked ({r_model}, {r_tokens} tok, {len(ai_cuts)} cut)")
                    elif r_err:
                        ai_meta["error"] = r_err
                        report(14, f"AI retake check fallback: {r_err[:90]}")
            _save_ckpt("stage1_transcript.json", {
                "orig_transcript": orig_transcript,
                "retake_cuts": retake_cuts,
                "last_word_end": last_word_end,
                "total_ai_tokens": total_ai_tokens,
                "ai_meta": ai_meta,
            })
        except Exception as exc:
            print(f"[auto_editor] Local transcription unavailable: {exc}")

    # 2. Silence detection + safe end hold + subtract repeated retakes (also restored from Stage 2 checkpoint!)
    ckpt2 = _load_ckpt("stage2_cuts.json")
    ckpt2_base = (checkpoint_dir / "stage2_base.mp4") if checkpoint_dir else None
    has_base_ckpt = bool(ckpt2 and ckpt2_base and ckpt2_base.is_file() and ckpt2_base.stat().st_size > 1000)

    if has_base_ckpt:
        segments = [tuple(x) for x in (ckpt2.get("segments") or [])]
        cut_times = list(ckpt2.get("cut_times") or [])
        edited_dur = float(ckpt2.get("edited_dur") or orig_dur)
        resumed_stages.append("base_cut")
    else:
        if trim_silences and has_audio:
            report(16, "Detecting silences & removing retakes")
            segments = detect_speech_segments(src, orig_dur, has_audio, last_word_end=last_word_end)
        else:
            segments = [(0.0, orig_dur)]
        if retake_cuts:
            segments = subtract_cuts_from_segments(segments, retake_cuts)

    with tempfile.TemporaryDirectory(prefix="vs_edit_") as tmp_str:
        tmp = Path(tmp_str)
        base_mp4 = ckpt2_base if ckpt2_base is not None else (tmp / "base.mp4")
        video_only_mp4 = tmp / "edited_v.mp4"

        # 3. Render tightened base cut (or reuse saved checkpoint directly!)
        if has_base_ckpt:
            report(34, f"Resumed tightened base cut from checkpoint ({len(segments)} cuts)")
        else:
            report(24, f"Tightening video ({len(segments)} cuts, {len(retake_cuts)} retakes removed)")
            cut_times, edited_dur = _build_base_edited_cut(
                src=src,
                dst=base_mp4,
                segments=segments,
                tw=tw,
                th=th,
                fps=fps,
                has_audio=has_audio,
                enable_zooms=enable_zooms,
                preset=preset,
                crf=crf,
                framing=framing,
            )
            _save_ckpt("stage2_cuts.json", {
                "segments": segments,
                "cut_times": cut_times,
                "edited_dur": edited_dur,
            })

        # 4. Remap transcript + AI Director beat plan (checkpointed so Resume spends 0 extra AI credits!)
        beat_table: list[dict] = []
        events: list[dict] = []
        ckpt3 = _load_ckpt("stage3_plan.json")
        if ckpt3 is not None:
            transcript = ckpt3.get("transcript") or {}
            events = list(ckpt3.get("events") or [])
            beat_table = list(ckpt3.get("beat_table") or [])
            total_ai_tokens = int(ckpt3.get("total_ai_tokens") or total_ai_tokens)
            ai_meta = ckpt3.get("ai_meta") or ai_meta
            resumed_stages.append("ai_plan")
            report(41, f"Resumed AI graphic plan from checkpoint ({len(events)} beats, 0 extra AI credits)")
        else:
            transcript = remap_transcript_to_segments(orig_transcript, segments) if orig_transcript.get("segments") else orig_transcript
            if transcript.get("segments"):
                if ai_provider != "off":
                    report(38, f"Directing graphics with {ai_provider.upper()} (transcript only)")
                events, beat_table, plan_ai = build_audio_synced_plan(
                    transcript,
                    edited_dur,
                    styles_dir=styles_dir,
                    user_headline=headline,
                    user_keywords=keywords,
                    broll_category=broll_category,
                    include_broll=include_broll,
                    ai_provider=ai_provider,
                    ai_api_key=ai_api_key,
                    edit_prompt=edit_prompt,
                    style_prompt=style_prompt,
                )
                total_ai_tokens += int(plan_ai.get("tokens") or 0)
                if plan_ai.get("used"):
                    ai_meta = {**plan_ai, "tokens": total_ai_tokens}
                    report(40, f"AI director planned {len(events)} beats ({plan_ai.get('model')}, {plan_ai.get('tokens', 0)} tok)")
                elif plan_ai.get("error") and not ai_meta.get("used"):
                    ai_meta["error"] = plan_ai["error"]
                    report(40, f"AI director fallback (using local rules): {plan_ai['error'][:90]}")
            _save_ckpt("stage3_plan.json", {
                "transcript": transcript,
                "events": events,
                "beat_table": beat_table,
                "total_ai_tokens": total_ai_tokens,
                "ai_meta": ai_meta,
            })

        # Export synchronized .srt subtitle file if requested
        srt_generated = False
        if (enable_subtitles or export_srt) and srt_path is not None and transcript.get("segments"):
            srt_generated = write_srt_file(transcript, srt_path, is_vertical=(th > tw))

        subtitle_chunks = build_subtitle_chunks(transcript, is_vertical=(th > tw)) if enable_subtitles and transcript.get("segments") else []
        sub_idx = 0

        broll_clip = None
        for ev in events:
            if ev.get("kind") == "pip_broll" and ev.get("broll_path"):
                broll_clip = Path(ev["broll_path"])
                break

        # Never invent unrelated generic filler text when audio has real speech!
        # Only fall back to minimal title card if there was NO transcribable speech AND user supplied headline/keywords.
        if not events and (headline.strip() or keywords.strip()):
            broll_clip = pick_broll_clip(styles_dir, broll_category) if (include_broll and broll_category != "auto") else None
            events = _build_edit_plan(
                duration=edited_dur,
                orig_duration=orig_dur,
                headline=headline,
                keywords_raw=keywords,
                include_broll=bool(broll_clip),
                broll_available=broll_clip is not None,
                segments_count=len(segments),
            )
            for ev in events:
                vis = ev.get("headline") or ev.get("text") or (broll_clip.stem if broll_clip else "")
                beat_table.append({
                    "time": f"{ev['start']:.1f}s – {ev['end']:.1f}s",
                    "type": ev["kind"].replace("_", " ").title(),
                    "spoken": "",
                    "visual": str(vis),
                })

        report(42, f"Rendering audio-synced graphics ({len(events)} beats · {layout_style})")
        grid_bg = build_grid_canvas(tw, th, theme_id)
        split_grid_bg = build_grid_canvas(tw, th // 2, theme_id) if layout_style == "split_50_50" else None
        try:
            _theme_obj = get_theme(theme_id)
            accent_rgb = hex_rgb(_theme_obj.get("accent", "#FF5500")) if isinstance(_theme_obj, dict) else (255, 85, 0)
        except Exception:
            accent_rgb = (255, 85, 0)
        if layout_style not in {"pip_corner", "pip_bottom_orbit", "split_50_50", "full_cutaway"}:
            layout_style = "pip_corner"
        pip_size = max(180, int(round(min(tw, th) * (0.31 if th > tw else 0.30))))
        if pip_size % 2 == 1:
            pip_size += 1
        border_px = max(5, round(pip_size * 0.022))
        mask_2d = create_circular_mask(pip_size)
        ring_rgba = create_circle_ring(pip_size, border_px, (255, 255, 255))

        margin_x = int(tw * 0.065)
        margin_y = int(th * 0.075)
        pip_centers = {
            "right": (tw - margin_x - pip_size / 2, th - margin_y - pip_size / 2),
            "left": (margin_x + pip_size / 2, th - margin_y - pip_size / 2),
        }

        # Lazy-open audio-matched B-roll cutaways (supports unlimited beats on long videos with flat RAM)
        broll_readers: dict[int, tuple[subprocess.Popen, np.ndarray | None]] = {}
        broll_ev = any(e["kind"] == "pip_broll" for e in events)
        broll_clip = next((Path(e["broll_path"]) for e in events if e["kind"] == "pip_broll" and e.get("broll_path")), None)

        # base_mp4 is already scaled/cropped to exact tw x th @ fps — skip redundant scale/crop/fps filters!
        cam_reader = _open_raw_reader(base_mp4, tw, th, fps, already_sized=True)
        writer = _open_raw_writer(video_only_mp4, tw, th, fps, preset, crf)

        frame_bytes = tw * th * 3
        total_est_frames = max(1, int(round(edited_dur * fps)))
        morph_sec = 0.40
        frame_idx = 0

        # Ensure sorted by start time so ev_ptr early-break is always exact
        events.sort(key=lambda e: e["start"])
        # Per-event static hold-frame caches (cuts ~75% of Pillow/Gaussian-blur work on held cards!)
        held_bg_cache: dict[int, np.ndarray] = {}
        held_lt_cache: dict[int, tuple[np.ndarray, int, int] | None] = {}
        last_sub_key: tuple[int, int, bool] | None = None
        last_sub_patch: tuple[np.ndarray, int, int] | None = None
        ev_ptr = 0
        n_events = len(events)

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Job cancelled while compositing frames.")
                raw = cam_reader.stdout.read(frame_bytes) if cam_reader.stdout else b""
                if len(raw) < frame_bytes:
                    break
                t_sec = frame_idx / fps

                # Advance past finished events & free their cached frames immediately (flat RAM on long videos!)
                while ev_ptr < n_events and events[ev_ptr]["end"] < t_sec:
                    held_bg_cache.pop(ev_ptr, None)
                    held_lt_cache.pop(ev_ptr, None)
                    ev_ptr += 1

                # Quick check: any active event or subtitle on this frame?
                sub_active_chunk = None
                if subtitle_chunks:
                    while sub_idx < len(subtitle_chunks) and subtitle_chunks[sub_idx]["end"] + 0.12 < t_sec:
                        sub_idx += 1
                    if sub_idx < len(subtitle_chunks):
                        ch = subtitle_chunks[sub_idx]
                        if ch["start"] - 0.05 <= t_sec <= ch["end"] + 0.12:
                            sub_active_chunk = ch

                active_ev_indices = []
                for ev_i in range(ev_ptr, n_events):
                    ev = events[ev_i]
                    if ev["start"] > t_sec:
                        break
                    if ev["start"] <= t_sec <= ev["end"]:
                        active_ev_indices.append(ev_i)

                # ZERO-COPY FAST PATH: plain facecam frame with zero active graphics/subtitles!
                if not active_ev_indices and sub_active_chunk is None:
                    if writer.stdin:
                        writer.stdin.write(raw)
                    frame_idx += 1
                    if frame_idx % 30 == 0:
                        pct = 42.0 + min(42.0, (frame_idx / total_est_frames) * 42.0)
                        report(pct, f"Compositing motion graphics ({frame_idx}/{total_est_frames}f)")
                    continue

                cam_rgb = np.frombuffer(raw, dtype=np.uint8).reshape((th, tw, 3))
                out_rgb = cam_rgb
                on_light_bg = False

                for ev_i in active_ev_indices:
                    ev = events[ev_i]
                    st, en = ev["start"], ev["end"]
                    dur_ev = max(0.1, en - st)
                    t_norm = (t_sec - st) / dur_ev

                    if ev["kind"] == "lower_third":
                        if 0.24 <= t_norm <= 0.76:
                            patch = held_lt_cache.get(ev_i)
                            if ev_i not in held_lt_cache:
                                badge = render_lower_third_overlay(
                                    tw, th, theme_id, ev["text"], 0.50,
                                    reserve_subtitle_space=bool(subtitle_chunks),
                                )
                                patch = _crop_rgba_overlay(badge)
                                held_lt_cache[ev_i] = patch
                        else:
                            badge = render_lower_third_overlay(
                                tw, th, theme_id, ev["text"], t_norm,
                                reserve_subtitle_space=bool(subtitle_chunks),
                            )
                            patch = _crop_rgba_overlay(badge)
                        out_rgb = _blend_rgba_bbox(out_rgb, patch)

                    elif ev["kind"] == "pip_graphic":
                        on_light_bg = True
                        variant = ev.get("variant", "kinetic_title")
                        hold_start = 0.78 if variant == "checklist_card" else 0.58
                        if hold_start <= t_norm <= 0.87 and ev_i in held_bg_cache:
                            bg_arr = held_bg_cache[ev_i]
                        else:
                            bg_pil = render_graphic_frame(
                                grid_bg=split_grid_bg if split_grid_bg is not None else grid_bg,
                                theme_id=theme_id,
                                headline=ev["headline"],
                                metric_text=ev.get("metric_text", ""),
                                t_norm=t_norm,
                                variant=variant,
                                progress_val=ev.get("progress_val", 0.72),
                                items=ev.get("items"),
                            )
                            bg_arr = np.asarray(bg_pil, dtype=np.uint8)
                            if hold_start <= t_norm <= 0.87:
                                held_bg_cache[ev_i] = bg_arr
                        morph_in = min(1.0, (t_sec - st) / morph_sec)
                        morph_out = min(1.0, (en - t_sec) / morph_sec)
                        morph = min(morph_in, morph_out)
                        out_rgb = _apply_event_layout(
                            layout_style=layout_style,
                            bg_rgb=bg_arr,
                            cam_rgb=out_rgb,
                            mask_2d=mask_2d,
                            ring_rgba=ring_rgba,
                            pip_size=pip_size,
                            pip_centers=pip_centers,
                            pip_side=ev.get("pip_side", "right"),
                            event_idx=ev_i,
                            t_norm=t_norm,
                            morph=morph,
                            accent_rgb=accent_rgb,
                        )

                    elif ev["kind"] == "pip_broll" and ev.get("broll_path"):
                        if ev_i not in broll_readers:
                            bp = Path(ev["broll_path"])
                            if bp.is_file():
                                broll_readers[ev_i] = (_open_raw_reader(bp, tw, th, fps, start_sec=1.0), None)
                        if ev_i not in broll_readers:
                            continue
                        br_proc, last_broll_rgb = broll_readers[ev_i]
                        braw = br_proc.stdout.read(frame_bytes) if br_proc.stdout else b""
                        if len(braw) == frame_bytes:
                            last_broll_rgb = np.frombuffer(braw, dtype=np.uint8).reshape((th, tw, 3))
                            broll_readers[ev_i] = (br_proc, last_broll_rgb)
                        bg_arr = last_broll_rgb if last_broll_rgb is not None else np.asarray(grid_bg.convert("RGB"), dtype=np.uint8)
                        morph_in = min(1.0, (t_sec - st) / morph_sec)
                        morph_out = min(1.0, (en - t_sec) / morph_sec)
                        morph = min(morph_in, morph_out)
                        out_rgb = _apply_event_layout(
                            layout_style=layout_style,
                            bg_rgb=bg_arr,
                            cam_rgb=out_rgb,
                            mask_2d=mask_2d,
                            ring_rgba=ring_rgba,
                            pip_size=pip_size,
                            pip_centers=pip_centers,
                            pip_side=ev.get("pip_side", "left"),
                            event_idx=ev_i,
                            t_norm=t_norm,
                            morph=morph,
                            accent_rgb=accent_rgb,
                        )
                        if t_sec + (1.0 / fps) > en:
                            if br_proc.stdout:
                                br_proc.stdout.close()
                            br_proc.kill()
                            br_proc.wait()
                            broll_readers.pop(ev_i, None)

                if sub_active_chunk is not None:
                    # Cache subtitle RGBA patch until active spoken word changes!
                    words = sub_active_chunk.get("words") or []
                    w_idx = -1
                    for wi, wd in enumerate(words):
                        if float(wd.get("start", 0.0)) <= t_sec <= float(wd.get("end", 0.0)) + 0.08:
                            w_idx = wi
                            break
                        if float(wd.get("start", 0.0)) <= t_sec:
                            w_idx = wi
                    s_key = (sub_idx, w_idx, on_light_bg)
                    if s_key != last_sub_key:
                        sub_ov = render_subtitle_overlay(tw, th, theme_id, sub_active_chunk, t_sec, on_light_bg=on_light_bg)
                        last_sub_patch = _crop_rgba_overlay(sub_ov)
                        last_sub_key = s_key
                    out_rgb = _blend_rgba_bbox(out_rgb, last_sub_patch)

                if writer.stdin:
                    writer.stdin.write(out_rgb.tobytes())
                frame_idx += 1

                if frame_idx % 30 == 0:
                    pct = 42.0 + min(42.0, (frame_idx / total_est_frames) * 42.0)
                    report(pct, f"Compositing motion graphics ({frame_idx}/{total_est_frames}f)")
        finally:
            if cam_reader.stdout:
                cam_reader.stdout.close()
            cam_reader.wait()
            for br_proc, _ in broll_readers.values():
                if br_proc.stdout:
                    br_proc.stdout.close()
                br_proc.kill()
                br_proc.wait()
            if writer.stdin:
                writer.stdin.close()
            err = writer.stderr.read().decode("utf-8", errors="ignore") if writer.stderr else ""
            rc = writer.wait()
            if rc != 0:
                raise RuntimeError(f"Motion graphics encode failed: {err.strip()[-600:]}")

        # 4. Build synced SFX timeline using real Styles folder WAVs
        sfx_events: list[tuple[float, Path, float]] = []
        if enable_sfx and styles_dir:
            whoosh = find_sfx(styles_dir, "c01_transitions", "silk_air_whoosh")
            pop = find_sfx(styles_dir, "c03_ui_pops", "soft_wooden_pop")
            click = find_sfx(styles_dir, "c02_tactile_clicks", "ceramic_keycap")
            chime = find_sfx(styles_dir, "c05_payoff_chimes", "minimal_bell_ping")

            for ev in events:
                if ev["kind"] in ("pip_graphic", "pip_broll") and whoosh:
                    sfx_events.append((ev["start"], whoosh, -17.0))
                    sfx_events.append((max(0.0, ev["end"] - 0.18), whoosh, -19.0))
                elif ev["kind"] == "lower_third" and pop:
                    sfx_events.append((ev["start"], pop, -16.0))
            # Subtle clicks on a few jump cuts
            if click:
                for ct in cut_times[:4]:
                    if all(abs(ct - s[0]) > 0.7 for s in sfx_events):
                        sfx_events.append((ct, click, -22.0))
            if chime and edited_dur > 4.0:
                sfx_events.append((max(0.2, edited_dur - 1.1), chime, -20.0))
            sfx_events.sort(key=lambda x: x[0])

        report(88, "Mixing audio, SFX & loudness")
        _mix_audio_with_sfx(
            base_video=base_mp4,
            edited_video_only=video_only_mp4,
            dst=dst,
            has_audio=has_audio,
            sfx_events=sfx_events,
            normalize_audio=normalize_audio,
            audio_bitrate=audio_bitrate,
        )

    # Build an engine-independent reusable Composition JSON so the user can edit/re-render with 0 AI calls
    composition_dict: dict | None = None
    try:
        from motion_graphics import THEMES, build_theme_dict_from_custom
        from scene_schema import legacy_events_to_composition

        theme_dict = (
            build_theme_dict_from_custom(custom_theme)
            if custom_theme
            else dict(THEMES.get(theme_id) or next(iter(THEMES.values())))
        )
        theme_dict["id"] = theme_id
        comp = legacy_events_to_composition(
            title=(headline or Path(src).stem).replace("_", " ").strip()[:80],
            width=tw,
            height=th,
            fps=fps,
            duration_sec=edited_dur,
            theme_dict=theme_dict,
            events=events,
            transcript=transcript,
            sfx_events=sfx_events,
            source_name=Path(src).name,
            renderer_backend="pillow",
            metadata={
                "orig_duration_sec": round(orig_dur, 2),
                "retakes_removed": len(retake_cuts),
                "silence_removed_sec": round(max(0.0, orig_dur - edited_dur), 2),
                "ai_provider": ai_meta.get("provider", "local"),
            },
        )
        composition_dict = comp.model_dump()
    except Exception as exc:
        print(f"[auto_editor] Composition export skipped: {exc}", flush=True)

    # Clean up checkpoint directory once final MP4 completed successfully
    if checkpoint_dir and checkpoint_dir.exists():
        shutil.rmtree(checkpoint_dir, ignore_errors=True)

    elapsed = round(time.time() - t0, 2)
    return {
        "segments_kept": len(segments),
        "resumed_stages": resumed_stages,
        "orig_duration_sec": round(orig_dur, 2),
        "edited_duration_sec": round(edited_dur, 2),
        "silence_removed_sec": round(max(0.0, orig_dur - edited_dur), 2),
        "retakes_removed": len(retake_cuts),
        "retake_snippets": [c["text"] for c in retake_cuts],
        "events_rendered": [e["kind"] for e in events],
        "broll_used": broll_clip.name if broll_ev and broll_clip else None,
        "sfx_count": len(sfx_events),
        "theme_id": theme_id,
        "layout_style": layout_style,
        "audio_synced": bool(transcript.get("segments")),
        "transcript_language": transcript.get("language", ""),
        "transcript_text": transcript.get("full_text", ""),
        "subtitles_burned": bool(enable_subtitles and subtitle_chunks),
        "srt_file": srt_path.name if srt_generated and srt_path else None,
        "ai_director": ai_meta,
        "ai_tokens_used": total_ai_tokens,
        "edit_prompt": (edit_prompt or "").strip(),
        "beat_table": beat_table,
        "composition": composition_dict,
        "elapsed_sec": elapsed,
    }
