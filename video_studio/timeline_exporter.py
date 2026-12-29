"""
Real NLE timeline exporters for Video Studio processed jobs.

Generates genuine, standards-compliant timeline interchange files directly
from job metadata (outputs, edit_summary.beat_table, SRT captions, and
optional Composition JSON) — zero AI calls required:

1. Adobe Premiere Pro: FCP7 XML (xmeml v4) — File -> Import in Premiere Pro,
   DaVinci Resolve, and Final Cut Pro.
2. CapCut Desktop: CapCut draft folder ZIP (draft_content.json +
   draft_meta_info.json + subtitles.srt + README_CAPCUT.txt).
3. VN Video Editor: VN-compatible ZIP (Apple FCPXML v1.9 + FCP7 XML fallback
   + subtitles.srt + markers.csv + README_VN.txt). Note: VN's internal .vn
   project archive is proprietary/undocumented, so we export real open formats
   VN imports cleanly rather than fabricating a fake binary .vn file.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.dom import minidom


@dataclass
class TimelineClip:
    name: str
    filename: str
    start_sec: float
    end_sec: float
    source_in_sec: float = 0.0
    source_out_sec: float = 0.0
    width: int = 1920
    height: int = 1080
    has_audio: bool = True


@dataclass
class TimelineMarker:
    name: str
    comment: str
    start_sec: float
    end_sec: float
    kind: str = "graphic"  # graphic | broll | lower_third | caption


@dataclass
class SubtitleEntry:
    index: int
    start_sec: float
    end_sec: float
    text: str


@dataclass
class JobTimelineData:
    job_id: str
    project_name: str
    stem: str
    width: int
    height: int
    fps: float
    duration_sec: float
    has_audio: bool
    clips: list[TimelineClip] = field(default_factory=list)
    markers: list[TimelineMarker] = field(default_factory=list)
    subtitles: list[SubtitleEntry] = field(default_factory=list)
    srt_text: str = ""
    retake_snippets: list[str] = field(default_factory=list)


_TIME_RANGE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*s?\s*[–—-]\s*([0-9]+(?:\.[0-9]+)?)\s*s?")
_SRT_TIME_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")


def _safe_stem(name: str) -> str:
    stem = Path(name or "video_edit").stem
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    return (cleaned or "video_edit")[:80]


def _parse_srt_time(ts: str) -> float:
    m = _SRT_TIME_RE.search(ts or "")
    if not m:
        return 0.0
    hh, mm, ss, ms = (int(g) for g in m.groups())
    return hh * 3600.0 + mm * 60.0 + ss + (ms / 1000.0)


def parse_srt(srt_text: str) -> list[SubtitleEntry]:
    entries: list[SubtitleEntry] = []
    if not srt_text:
        return entries
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    idx = 1
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        arrow_idx = 0 if "-->" in lines[0] else (1 if "-->" in lines[1] else -1)
        if arrow_idx < 0:
            continue
        parts = lines[arrow_idx].split("-->")
        if len(parts) != 2:
            continue
        st = _parse_srt_time(parts[0])
        en = _parse_srt_time(parts[1])
        txt = " ".join(lines[arrow_idx + 1 :]).strip()
        if txt and en > st:
            entries.append(SubtitleEntry(index=idx, start_sec=round(st, 3), end_sec=round(en, 3), text=txt))
            idx += 1
    return entries


def _rate_info(fps: float) -> tuple[int, bool]:
    f = float(fps or 30.0)
    if abs(f - 23.976) < 0.05:
        return 24, True
    if abs(f - 29.97) < 0.05:
        return 30, True
    if abs(f - 59.94) < 0.05:
        return 60, True
    tb = max(1, min(120, int(round(f))))
    return tb, False


def _sec_to_frames(sec: float, timebase: int) -> int:
    return max(0, int(round(max(0.0, float(sec or 0.0)) * timebase)))


def _sec_to_us(sec: float) -> int:
    return max(0, int(round(max(0.0, float(sec or 0.0)) * 1_000_000)))


def _pretty_xml(root: ET.Element) -> bytes:
    rough = ET.tostring(root, encoding="utf-8")
    parsed = minidom.parseString(rough)
    return parsed.toprettyxml(indent="  ", encoding="utf-8")


def _file_url(filename: str) -> str:
    # Use clean filename-based URL so editors can relink directly inside their download folder
    return f"file://localhost/{urllib.parse.quote(Path(filename).name)}"


def _aspect_label(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "original"
    r = width / height
    if abs(r - (9 / 16)) < 0.08:
        return "9:16"
    if abs(r - (16 / 9)) < 0.08:
        return "16:9"
    if abs(r - 1.0) < 0.06:
        return "1:1"
    if abs(r - (4 / 5)) < 0.06:
        return "4:5"
    return "original"


def _format_srt_ts(sec: float) -> str:
    total_ms = max(0, int(round(sec * 1000)))
    hh, rem = divmod(total_ms, 3_600_000)
    mm, rem = divmod(rem, 60_000)
    ss, ms = divmod(rem, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def build_srt_from_entries(entries: list[SubtitleEntry]) -> str:
    lines: list[str] = []
    for i, e in enumerate(entries, start=1):
        lines.append(str(i))
        lines.append(f"{_format_srt_ts(e.start_sec)} --> {_format_srt_ts(e.end_sec)}")
        lines.append(e.text)
        lines.append("")
    return "\n".join(lines).strip() + ("\n" if lines else "")


def extract_job_timeline(
    job: dict[str, Any],
    *,
    srt_text: str = "",
    composition: dict[str, Any] | None = None,
) -> JobTimelineData:
    res = job.get("result") or {}
    src_meta = res.get("source_meta") or {}
    edit_sum = res.get("edit_summary") or {}
    outputs = res.get("outputs") or []

    orig_name = job.get("original_name") or res.get("source_name") or f"video_{job.get('id', 'edit')}.mp4"
    stem = _safe_stem(orig_name)
    fps = float(src_meta.get("fps") or (composition or {}).get("fps") or 30.0)
    has_audio = bool(src_meta.get("has_audio", True))

    width = int((outputs[0].get("width") if outputs else 0) or src_meta.get("width") or (composition or {}).get("width") or 1920)
    height = int((outputs[0].get("height") if outputs else 0) or src_meta.get("height") or (composition or {}).get("height") or 1080)

    clips: list[TimelineClip] = []
    cursor = 0.0
    for idx, out in enumerate(outputs, start=1):
        dur = max(0.1, float(out.get("duration_sec") or (float(out.get("end_sec") or 0) - float(out.get("start_sec") or 0)) or 1.0))
        fname = Path(str(out.get("filename") or f"{stem}_{idx}.mp4")).name
        clips.append(
            TimelineClip(
                name=Path(fname).stem,
                filename=fname,
                start_sec=round(cursor, 3),
                end_sec=round(cursor + dur, 3),
                source_in_sec=0.0,
                source_out_sec=round(dur, 3),
                width=int(out.get("width") or width),
                height=int(out.get("height") or height),
                has_audio=has_audio,
            )
        )
        cursor += dur

    if not clips:
        fallback_dur = max(
            1.0,
            float(edit_sum.get("edited_duration_sec") or job.get("edited_duration_sec") or src_meta.get("duration") or job.get("source_duration_sec") or 10.0),
        )
        clips.append(
            TimelineClip(
                name=stem,
                filename=Path(orig_name).name,
                start_sec=0.0,
                end_sec=round(fallback_dur, 3),
                source_in_sec=0.0,
                source_out_sec=round(fallback_dur, 3),
                width=width,
                height=height,
                has_audio=has_audio,
            )
        )
        cursor = fallback_dur

    total_dur = max(cursor, float(edit_sum.get("edited_duration_sec") or 0.0), 0.5)

    # Extract graphic/lower-third/B-roll markers from composition scenes (preferred) or edit_summary.beat_table
    markers: list[TimelineMarker] = []
    if composition and isinstance(composition.get("scenes"), list):
        for sc in composition["scenes"]:
            if not sc.get("enabled", True) or sc.get("type") == "video_clip":
                continue
            st = max(0.0, float(sc.get("start") or 0.0))
            en = max(st + 0.5, float(sc.get("end") or (st + 2.5)))
            st_type = str(sc.get("type") or "graphic")
            kind = "broll" if "broll" in st_type else ("lower_third" if "lower_third" in st_type else "graphic")
            title = str(sc.get("headline") or sc.get("label") or st_type.replace("_", " ").title()).strip()
            detail = str(sc.get("subtext") or sc.get("metric_text") or "").strip()
            markers.append(TimelineMarker(name=title[:80], comment=f"[{st_type}] {detail}".strip(), start_sec=round(st, 3), end_sec=round(en, 3), kind=kind))
    else:
        for beat in edit_sum.get("beat_table") or []:
            rng = str(beat.get("time") or "")
            m = _TIME_RANGE_RE.search(rng)
            if not m:
                continue
            st = max(0.0, float(m.group(1)))
            en = max(st + 0.5, float(m.group(2)))
            btype = str(beat.get("type") or "Graphic")
            kind = "broll" if "b-roll" in btype.lower() else ("lower_third" if "lower" in btype.lower() else "graphic")
            spoken = str(beat.get("spoken") or "").strip()
            visual = str(beat.get("visual") or spoken or btype).strip()
            markers.append(TimelineMarker(name=visual[:80], comment=f"[{btype}] {spoken}".strip(), start_sec=round(st, 3), end_sec=round(en, 3), kind=kind))

    # Extract subtitles from SRT file or composition.subtitles
    subs = parse_srt(srt_text)
    if not subs and composition and isinstance(composition.get("subtitles"), list):
        idx = 1
        for cue in composition["subtitles"]:
            if not cue.get("enabled", True):
                continue
            txt = str(cue.get("text") or "").strip()
            st = max(0.0, float(cue.get("start") or 0.0))
            en = max(st + 0.25, float(cue.get("end") or (st + 1.5)))
            if txt:
                subs.append(SubtitleEntry(index=idx, start_sec=round(st, 3), end_sec=round(en, 3), text=txt))
                idx += 1

    final_srt = srt_text if srt_text.strip() else build_srt_from_entries(subs)

    return JobTimelineData(
        job_id=str(job.get("id") or ""),
        project_name=f"{stem} (Video Studio)",
        stem=stem,
        width=width,
        height=height,
        fps=fps,
        duration_sec=round(total_dur, 3),
        has_audio=has_audio,
        clips=clips,
        markers=sorted(markers, key=lambda x: x.start_sec),
        subtitles=subs,
        srt_text=final_srt,
        retake_snippets=[str(x) for x in (edit_sum.get("retake_snippets") or [])[:12]],
    )


def build_premiere_fcp7_xml(data: JobTimelineData) -> bytes:
    """Build genuine Adobe Premiere Pro / DaVinci Resolve compatible FCP7 XML (xmeml v4)."""
    timebase, ntsc = _rate_info(data.fps)
    ntsc_str = "TRUE" if ntsc else "FALSE"
    total_frames = _sec_to_frames(data.duration_sec, timebase)

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence", id=f"seq_{data.job_id or 'vs'}")
    ET.SubElement(seq, "name").text = data.project_name
    ET.SubElement(seq, "duration").text = str(total_frames)

    rate = ET.SubElement(seq, "rate")
    ET.SubElement(rate, "timebase").text = str(timebase)
    ET.SubElement(rate, "ntsc").text = ntsc_str

    tc = ET.SubElement(seq, "timecode")
    tc_rate = ET.SubElement(tc, "rate")
    ET.SubElement(tc_rate, "timebase").text = str(timebase)
    ET.SubElement(tc_rate, "ntsc").text = ntsc_str
    ET.SubElement(tc, "string").text = "00:00:00:00"
    ET.SubElement(tc, "frame").text = "0"
    ET.SubElement(tc, "displayformat").text = "NDF"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    fmt = ET.SubElement(video, "format")
    sc = ET.SubElement(fmt, "samplecharacteristics")
    sc_rate = ET.SubElement(sc, "rate")
    ET.SubElement(sc_rate, "timebase").text = str(timebase)
    ET.SubElement(sc_rate, "ntsc").text = ntsc_str
    ET.SubElement(sc, "width").text = str(data.width)
    ET.SubElement(sc, "height").text = str(data.height)
    ET.SubElement(sc, "pixelaspectratio").text = "square"

    v_track = ET.SubElement(video, "track")
    ET.SubElement(v_track, "enabled").text = "TRUE"
    ET.SubElement(v_track, "locked").text = "FALSE"

    for i, clip in enumerate(data.clips, start=1):
        st_f = _sec_to_frames(clip.start_sec, timebase)
        en_f = max(st_f + 1, _sec_to_frames(clip.end_sec, timebase))
        in_f = _sec_to_frames(clip.source_in_sec, timebase)
        out_f = max(in_f + 1, _sec_to_frames(clip.source_out_sec, timebase))

        ci = ET.SubElement(v_track, "clipitem", id=f"vclip_{i}")
        ET.SubElement(ci, "name").text = clip.name
        ET.SubElement(ci, "duration").text = str(out_f)
        c_rate = ET.SubElement(ci, "rate")
        ET.SubElement(c_rate, "timebase").text = str(timebase)
        ET.SubElement(c_rate, "ntsc").text = ntsc_str
        ET.SubElement(ci, "start").text = str(st_f)
        ET.SubElement(ci, "end").text = str(en_f)
        ET.SubElement(ci, "in").text = str(in_f)
        ET.SubElement(ci, "out").text = str(out_f)

        f_el = ET.SubElement(ci, "file", id=f"file_{i}")
        ET.SubElement(f_el, "name").text = clip.filename
        ET.SubElement(f_el, "pathurl").text = _file_url(clip.filename)
        f_rate = ET.SubElement(f_el, "rate")
        ET.SubElement(f_rate, "timebase").text = str(timebase)
        ET.SubElement(f_rate, "ntsc").text = ntsc_str
        ET.SubElement(f_el, "duration").text = str(out_f)
        fm = ET.SubElement(f_el, "media")
        fv = ET.SubElement(fm, "video")
        fvs = ET.SubElement(fv, "samplecharacteristics")
        ET.SubElement(fvs, "width").text = str(clip.width)
        ET.SubElement(fvs, "height").text = str(clip.height)
        if clip.has_audio:
            fa = ET.SubElement(fm, "audio")
            ET.SubElement(fa, "channelcount").text = "2"

        if clip.has_audio:
            link_v = ET.SubElement(ci, "link")
            ET.SubElement(link_v, "linkclipref").text = f"vclip_{i}"
            ET.SubElement(link_v, "mediatype").text = "video"
            ET.SubElement(link_v, "trackindex").text = "1"
            ET.SubElement(link_v, "clipindex").text = str(i)
            link_a = ET.SubElement(ci, "link")
            ET.SubElement(link_a, "linkclipref").text = f"aclip_{i}_1"
            ET.SubElement(link_a, "mediatype").text = "audio"
            ET.SubElement(link_a, "trackindex").text = "1"
            ET.SubElement(link_a, "clipindex").text = str(i)

    # Stereo audio track matching video clip timings
    if data.has_audio:
        audio = ET.SubElement(media, "audio")
        ET.SubElement(audio, "numOutputChannels").text = "2"
        a_fmt = ET.SubElement(audio, "format")
        a_sc = ET.SubElement(a_fmt, "samplecharacteristics")
        ET.SubElement(a_sc, "depth").text = "16"
        ET.SubElement(a_sc, "samplerate").text = "48000"

        for ch_idx in (1, 2):
            a_track = ET.SubElement(audio, "track")
            ET.SubElement(a_track, "enabled").text = "TRUE"
            ET.SubElement(a_track, "locked").text = "FALSE"
            for i, clip in enumerate(data.clips, start=1):
                st_f = _sec_to_frames(clip.start_sec, timebase)
                en_f = max(st_f + 1, _sec_to_frames(clip.end_sec, timebase))
                in_f = _sec_to_frames(clip.source_in_sec, timebase)
                out_f = max(in_f + 1, _sec_to_frames(clip.source_out_sec, timebase))
                aci = ET.SubElement(a_track, "clipitem", id=f"aclip_{i}_{ch_idx}")
                ET.SubElement(aci, "name").text = clip.name
                ET.SubElement(aci, "duration").text = str(out_f)
                ar = ET.SubElement(aci, "rate")
                ET.SubElement(ar, "timebase").text = str(timebase)
                ET.SubElement(ar, "ntsc").text = ntsc_str
                ET.SubElement(aci, "start").text = str(st_f)
                ET.SubElement(aci, "end").text = str(en_f)
                ET.SubElement(aci, "in").text = str(in_f)
                ET.SubElement(aci, "out").text = str(out_f)
                ET.SubElement(aci, "file", id=f"file_{i}")
                st_tr = ET.SubElement(aci, "sourcetrack")
                ET.SubElement(st_tr, "mediatype").text = "audio"
                ET.SubElement(st_tr, "trackindex").text = str(ch_idx)

    # Sequence markers for graphics/B-roll beats and subtitle cues
    for mk in data.markers:
        m_el = ET.SubElement(seq, "marker")
        ET.SubElement(m_el, "name").text = mk.name
        ET.SubElement(m_el, "comment").text = mk.comment
        ET.SubElement(m_el, "in").text = str(_sec_to_frames(mk.start_sec, timebase))
        ET.SubElement(m_el, "out").text = str(_sec_to_frames(mk.end_sec, timebase))

    for sub in data.subtitles:
        m_el = ET.SubElement(seq, "marker")
        ET.SubElement(m_el, "name").text = f"Caption: {sub.text[:48]}"
        ET.SubElement(m_el, "comment").text = sub.text
        ET.SubElement(m_el, "in").text = str(_sec_to_frames(sub.start_sec, timebase))
        ET.SubElement(m_el, "out").text = str(_sec_to_frames(sub.end_sec, timebase))

    return _pretty_xml(xmeml)


def build_fcpxml_v19(data: JobTimelineData) -> bytes:
    """Build valid Apple FCPXML v1.9 (imported by VN Desktop, Final Cut Pro, DaVinci Resolve)."""
    timebase, ntsc = _rate_info(data.fps)
    fd_num, fd_den = (1001, timebase * 1000) if ntsc else (1, timebase)

    def _ft(sec: float) -> str:
        frames = _sec_to_frames(sec, timebase)
        return f"{frames * fd_num}/{fd_den}s"

    fcpxml = ET.Element("fcpxml", version="1.9")
    resources = ET.SubElement(fcpxml, "resources")
    ET.SubElement(
        resources,
        "format",
        id="r1",
        name=f"FFVideoFormat{data.height}p{timebase}",
        frameDuration=f"{fd_num}/{fd_den}s",
        width=str(data.width),
        height=str(data.height),
    )

    for i, clip in enumerate(data.clips, start=1):
        rid = f"r{i + 1}"
        asset = ET.SubElement(
            resources,
            "asset",
            id=rid,
            name=clip.name,
            src=_file_url(clip.filename),
            start="0s",
            duration=_ft(clip.source_out_sec - clip.source_in_sec),
            hasVideo="1",
            hasAudio="1" if clip.has_audio else "0",
            format="r1",
        )
        ET.SubElement(asset, "media-rep", kind="original-media", src=_file_url(clip.filename))

    library = ET.SubElement(fcpxml, "library")
    event = ET.SubElement(library, "event", name="Video Studio Export")
    project = ET.SubElement(event, "project", name=data.project_name)
    sequence = ET.SubElement(
        project,
        "sequence",
        format="r1",
        duration=_ft(data.duration_sec),
        tcStart="0s",
        tcFormat="NDF",
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(sequence, "spine")

    for i, clip in enumerate(data.clips, start=1):
        ac = ET.SubElement(
            spine,
            "asset-clip",
            name=clip.name,
            ref=f"r{i + 1}",
            offset=_ft(clip.start_sec),
            start=_ft(clip.source_in_sec),
            duration=_ft(clip.end_sec - clip.start_sec),
            format="r1",
        )
        # Attach markers that fall inside this clip
        for mk in data.markers:
            if clip.start_sec <= mk.start_sec < clip.end_sec:
                rel_st = mk.start_sec - clip.start_sec
                ET.SubElement(
                    ac,
                    "marker",
                    start=_ft(rel_st),
                    duration=_ft(max(0.2, mk.end_sec - mk.start_sec)),
                    value=mk.name,
                    note=mk.comment,
                )
        for sub in data.subtitles:
            if clip.start_sec <= sub.start_sec < clip.end_sec:
                rel_st = sub.start_sec - clip.start_sec
                ET.SubElement(
                    ac,
                    "marker",
                    start=_ft(rel_st),
                    duration=_ft(max(0.2, sub.end_sec - sub.start_sec)),
                    value=f"Caption: {sub.text[:48]}",
                    note=sub.text,
                )

    return _pretty_xml(fcpxml)


def _capcut_text_material(mat_id: str, text: str, font_size: float = 6.0, color: list[float] | None = None) -> dict[str, Any]:
    content_obj = {
        "styles": [
            {
                "fill": {"alpha": 1.0, "content": {"render_type": "solid", "solid": {"color": color or [1.0, 1.0, 1.0]}}},
                "range": [0, len(text)],
                "size": font_size,
            }
        ],
        "text": text,
    }
    return {
        "id": mat_id,
        "type": "text",
        "content": json.dumps(content_obj, ensure_ascii=False),
        "alignment": 1,
        "font_size": font_size,
        "global_alpha": 1.0,
        "text_color": "#FFFFFF",
        "background_color": "#000000",
        "background_alpha": 0.65,
        "border_width": 0.0,
    }


def build_capcut_draft_zip(data: JobTimelineData) -> bytes:
    """
    Build a genuine CapCut Desktop draft folder ZIP containing:
    - draft_content.json (canvas, video track, subtitle text track, graphic/beat marker text track)
    - draft_meta_info.json
    - subtitles.srt (when captions exist)
    - README_CAPCUT.txt
    """
    draft_id = str(uuid.uuid4()).upper()
    now_us = int(time.time() * 1_000_000)
    total_us = _sec_to_us(data.duration_sec)
    folder = f"{data.stem}_capcut"

    video_materials: list[dict[str, Any]] = []
    text_materials: list[dict[str, Any]] = []
    video_segments: list[dict[str, Any]] = []
    sub_segments: list[dict[str, Any]] = []
    marker_segments: list[dict[str, Any]] = []

    for clip in data.clips:
        mid = str(uuid.uuid4()).upper()
        dur_us = max(100_000, _sec_to_us(clip.end_sec - clip.start_sec))
        video_materials.append({
            "id": mid,
            "type": "video",
            "path": clip.filename,
            "material_name": clip.filename,
            "width": clip.width,
            "height": clip.height,
            "duration": dur_us,
            "has_audio": clip.has_audio,
            "category_name": "local",
        })
        video_segments.append({
            "id": str(uuid.uuid4()).upper(),
            "material_id": mid,
            "source_timerange": {"start": _sec_to_us(clip.source_in_sec), "duration": dur_us},
            "target_timerange": {"start": _sec_to_us(clip.start_sec), "duration": dur_us},
            "speed": 1.0,
            "volume": 1.0,
            "visible": True,
        })

    for sub in data.subtitles:
        mid = str(uuid.uuid4()).upper()
        dur_us = max(100_000, _sec_to_us(sub.end_sec - sub.start_sec))
        text_materials.append(_capcut_text_material(mid, sub.text, font_size=7.0, color=[1.0, 1.0, 1.0]))
        sub_segments.append({
            "id": str(uuid.uuid4()).upper(),
            "material_id": mid,
            "target_timerange": {"start": _sec_to_us(sub.start_sec), "duration": dur_us},
            "clip": {"transform": {"x": 0.0, "y": -0.78}, "scale": {"x": 1.0, "y": 1.0}, "alpha": 1.0},
            "visible": True,
        })

    for mk in data.markers:
        mid = str(uuid.uuid4()).upper()
        dur_us = max(200_000, _sec_to_us(mk.end_sec - mk.start_sec))
        text_materials.append(_capcut_text_material(mid, mk.name, font_size=8.0, color=[1.0, 0.55, 0.15]))
        marker_segments.append({
            "id": str(uuid.uuid4()).upper(),
            "material_id": mid,
            "target_timerange": {"start": _sec_to_us(mk.start_sec), "duration": dur_us},
            "clip": {"transform": {"x": 0.0, "y": 0.72}, "scale": {"x": 1.0, "y": 1.0}, "alpha": 0.9},
            "visible": True,
        })

    tracks: list[dict[str, Any]] = [
        {"id": str(uuid.uuid4()).upper(), "type": "video", "segments": video_segments},
    ]
    if sub_segments:
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "text", "segments": sub_segments})
    if marker_segments:
        tracks.append({"id": str(uuid.uuid4()).upper(), "type": "text", "segments": marker_segments})

    draft_content = {
        "id": draft_id,
        "name": data.project_name,
        "fps": float(data.fps),
        "duration": total_us,
        "canvas_config": {"width": data.width, "height": data.height, "ratio": _aspect_label(data.width, data.height)},
        "materials": {
            "videos": video_materials,
            "audios": [],
            "texts": text_materials,
            "transitions": [],
        },
        "tracks": tracks,
        "platform": {"app_source": "video_studio", "os": "desktop"},
    }

    draft_meta_info = {
        "draft_id": draft_id,
        "draft_name": data.project_name,
        "draft_fold_path": "",
        "draft_root_path": "",
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": total_us,
        "draft_materials": [{"type": 0, "value": [{"file_Path": c.filename, "extra_info": c.name} for c in data.clips]}],
    }

    readme = (
        f"CapCut Desktop Draft Export — {data.project_name}\n"
        "==================================================\n\n"
        "1. Unzip this folder into your CapCut Drafts directory:\n"
        "   - macOS:   ~/Movies/CapCut/User Data/Projects/com.lveditor.draft/\n"
        "   - Windows: %LOCALAPPDATA%\\CapCut\\User Data\\Projects\\com.lveditor.draft\\\n"
        "2. Place your downloaded MP4 file(s) alongside or relink them inside CapCut:\n"
        + "\n".join(f"   - {c.filename}" for c in data.clips)
        + "\n3. Open CapCut Desktop and open the project.\n"
        + ("   Tip: subtitles.srt is also included for manual caption import if preferred.\n" if data.srt_text else "")
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{folder}/draft_content.json", json.dumps(draft_content, indent=2, ensure_ascii=False))
        zf.writestr(f"{folder}/draft_meta_info.json", json.dumps(draft_meta_info, indent=2, ensure_ascii=False))
        if data.srt_text:
            zf.writestr(f"{folder}/subtitles.srt", data.srt_text)
        zf.writestr(f"{folder}/README_CAPCUT.txt", readme)
    return buf.getvalue()


def build_vn_export_zip(data: JobTimelineData) -> bytes:
    """
    Build a VN Video Editor compatible import package ZIP:
    - <stem>_vn_timeline.fcpxml (Apple FCPXML v1.9)
    - <stem>_vn_fcp7.xml (FCP7 XML fallback)
    - <stem>.srt (ready for VN Subtitles -> Import SRT)
    - markers.csv (cut/graphic/lower-third beat sheet)
    - README_VN.txt
    """
    fcpxml_bytes = build_fcpxml_v19(data)
    fcp7_bytes = build_premiere_fcp7_xml(data)

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(["Start (s)", "End (s)", "Type", "Label", "Details"])
    for mk in data.markers:
        writer.writerow([f"{mk.start_sec:.2f}", f"{mk.end_sec:.2f}", mk.kind, mk.name, mk.comment])
    for sub in data.subtitles:
        writer.writerow([f"{sub.start_sec:.2f}", f"{sub.end_sec:.2f}", "caption", sub.text[:48], sub.text])

    readme = (
        f"VN Video Editor Export Package — {data.project_name}\n"
        "===================================================\n\n"
        "Note: VN's internal .vn project archive is proprietary, so this package\n"
        "provides open, standard timeline files that VN imports cleanly:\n\n"
        f"1. {data.stem}_vn_timeline.fcpxml  — Apple FCPXML v1.9 timeline (VN Desktop / FCP / Resolve)\n"
        f"2. {data.stem}_vn_fcp7.xml         — FCP7 XML v4 fallback (Premiere / Resolve)\n"
        + (f"3. {data.stem}.srt                 — Captions (VN: Subtitles -> Import SRT)\n" if data.srt_text else "")
        + "4. markers.csv                     — Exact beat, B-roll, lower-third & caption timestamps\n\n"
        "Media file(s) to place in the same folder when relinking:\n"
        + "\n".join(f"   - {c.filename}" for c in data.clips)
        + "\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{data.stem}_vn_timeline.fcpxml", fcpxml_bytes)
        zf.writestr(f"{data.stem}_vn_fcp7.xml", fcp7_bytes)
        if data.srt_text:
            zf.writestr(f"{data.stem}.srt", data.srt_text)
        zf.writestr("markers.csv", csv_buf.getvalue())
        zf.writestr("README_VN.txt", readme)
    return buf.getvalue()
