"""
Engine-independent Composition & Scene JSON schema for Video Studio.

Designed so AI creates the creative structure ONCE as validated JSON (never arbitrary code),
and users can edit, rearrange, re-style, preview, and re-export repeatedly across ANY
rendering backend (Pillow, HyperFrames, or third-party plugins) with ZERO extra AI calls.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = 1

TrackKind = Literal["video", "graphics", "text", "subtitles", "audio", "image"]
SceneType = Literal[
    "video_clip",
    "kinetic_title",
    "lower_third",
    "callout_card",
    "metric_pulse",
    "checklist_card",
    "product_reveal",
    "infographic_bar",
    "cinematic_caption",
    "broll_scene",
    "image_overlay",
    "shape_overlay",
    "transition",
    "audio_sfx",
    "subtitle",
]
EasingType = Literal["ease_out_expo", "ease_out_cubic", "ease_in_out_cubic", "spring", "linear"]
AnimPreset = Literal["none", "fade", "slide_up", "slide_left", "scale_pop", "morph_pip", "reveal_wipe"]


class ThemeConfig(BaseModel):
    id: str = "d01_braun_swiss_orange"
    name: str = "Braun Swiss Orange"
    bg_color: str = "#F3F4F7"
    card_color: str = "#FFFFFF"
    ink_color: str = "#11151C"
    muted_color: str = "#646B78"
    accent_color: str = "#FF5500"
    grid_style: Literal["grid", "blueprint", "dots", "none"] = "grid"
    card_style: Literal["elevated", "bordered", "brutalist"] = "elevated"


class TransformConfig(BaseModel):
    x: float = Field(default=0.5, ge=-1.0, le=2.0, description="Normalized center X (0-1)")
    y: float = Field(default=0.5, ge=-1.0, le=2.0, description="Normalized center Y (0-1)")
    scale: float = Field(default=1.0, ge=0.1, le=4.0)
    rotation: float = Field(default=0.0, ge=-360.0, le=360.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    z_index: int = Field(default=10, ge=0, le=100)


class AnimationConfig(BaseModel):
    enter: AnimPreset = "slide_up"
    exit: AnimPreset = "fade"
    easing: EasingType = "ease_out_expo"
    enter_duration_sec: float = Field(default=0.35, ge=0.0, le=3.0)
    exit_duration_sec: float = Field(default=0.25, ge=0.0, le=3.0)


class StyleOverrides(BaseModel):
    color: str | None = None
    bg_color: str | None = None
    accent_color: str | None = None
    font_size: int | None = Field(default=None, ge=12, le=240)
    font_family: Literal["sans", "serif", "mono"] | None = None
    font_weight: Literal["regular", "bold"] | None = None
    text_align: Literal["left", "center", "right"] | None = None
    outline_color: str | None = None
    outline_width: int | None = Field(default=None, ge=0, le=24)
    border_radius: int | None = Field(default=None, ge=0, le=120)
    image_fit: Literal["contain", "cover", "stretch"] | None = None
    shape_kind: Literal["rect", "pill", "circle", "line", "frame"] | None = None
    pip_side: Literal["left", "right", "none"] = "right"


class MediaAsset(BaseModel):
    id: str = Field(default_factory=lambda: f"med_{uuid.uuid4().hex[:8]}")
    kind: Literal["video", "image", "audio", "broll"] = "image"
    name: str = ""
    url: str = ""
    local_path: str | None = None
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    peaks: list[float] = Field(default_factory=list)


class TransitionConfig(BaseModel):
    kind: Literal["none", "fade", "dissolve", "wipe_left", "wipe_right", "zoom_blur"] = "fade"
    duration_sec: float = Field(default=0.09, ge=0.0, le=2.0)


class BarDatum(BaseModel):
    label: str = Field(max_length=48)
    value: float = Field(ge=0.0)
    color: str | None = None


class SceneItem(BaseModel):
    id: str = Field(default_factory=lambda: f"sc_{uuid.uuid4().hex[:8]}")
    track_id: str = "trk_graphics"
    type: SceneType
    label: str = ""
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    enabled: bool = True

    # Content payload (JSON-configurable across engines)
    headline: str = ""
    subtext: str = ""
    metric_text: str = ""
    progress_val: float = Field(default=0.75, ge=0.0, le=1.0)
    items: list[str] = Field(default_factory=list)
    bars: list[BarDatum] = Field(default_factory=list)
    asset_path: str | None = None
    asset_label: str = ""

    # Layout, motion & visual overrides
    transform: TransformConfig = Field(default_factory=TransformConfig)
    animation: AnimationConfig = Field(default_factory=AnimationConfig)
    style: StyleOverrides = Field(default_factory=StyleOverrides)
    transition_in: TransitionConfig = Field(default_factory=lambda: TransitionConfig(kind="none", duration_sec=0.0))
    transition_out: TransitionConfig = Field(default_factory=lambda: TransitionConfig(kind="none", duration_sec=0.0))

    # Optional audio volume / mute for audio or video clips
    volume_db: float = Field(default=0.0, ge=-48.0, le=12.0)
    muted: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("headline", "subtext", "metric_text", "label", mode="before")
    @classmethod
    def _clean_text(cls, v: Any) -> str:
        return str(v or "").strip()[:320]

    @field_validator("items", mode="before")
    @classmethod
    def _clean_items(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            return []
        return [str(x).strip()[:120] for x in v[:8] if str(x).strip()]

    @model_validator(mode="after")
    def _check_times(self) -> "SceneItem":
        if self.end <= self.start:
            self.end = round(self.start + 0.5, 3)
        self.start = round(float(self.start), 3)
        self.end = round(float(self.end), 3)
        return self

    @property
    def duration(self) -> float:
        return round(max(0.1, self.end - self.start), 3)


class TimelineTrack(BaseModel):
    id: str
    name: str
    kind: TrackKind
    order: int = 0
    muted: bool = False
    hidden: bool = False
    locked: bool = False


class SubtitleCue(BaseModel):
    id: str = Field(default_factory=lambda: f"sub_{uuid.uuid4().hex[:8]}")
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    text: str
    enabled: bool = True
    words: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fix_span(self) -> "SubtitleCue":
        if self.end <= self.start:
            self.end = round(self.start + 0.4, 3)
        self.start = round(float(self.start), 3)
        self.end = round(float(self.end), 3)
        return self


class Composition(BaseModel):
    id: str = Field(default_factory=lambda: f"cmp_{uuid.uuid4().hex[:10]}")
    version: int = SCHEMA_VERSION
    title: str = "Untitled Composition"
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=240, le=3840)
    fps: float = Field(default=30.0, ge=10.0, le=60.0)
    duration_sec: float = Field(default=0.0, ge=0.0)
    renderer_backend: str = "pillow"
    theme: ThemeConfig = Field(default_factory=ThemeConfig)
    tracks: list[TimelineTrack] = Field(default_factory=list)
    scenes: list[SceneItem] = Field(default_factory=list)
    subtitles: list[SubtitleCue] = Field(default_factory=list)
    source_media_id: str | None = None
    media_assets: list[MediaAsset] = Field(default_factory=list)
    export_settings: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ensure_defaults(self) -> "Composition":
        if not self.tracks:
            self.tracks = default_tracks()
        if self.duration_sec <= 0.0:
            max_scene = max((s.end for s in self.scenes), default=0.0)
            max_sub = max((s.end for s in self.subtitles), default=0.0)
            self.duration_sec = round(max(max_scene, max_sub, 1.0), 3)
        return self

    def sorted_scenes(self, enabled_only: bool = True) -> list[SceneItem]:
        items = [s for s in self.scenes if s.enabled] if enabled_only else list(self.scenes)
        return sorted(items, key=lambda s: (s.start, s.transform.z_index, s.id))

    def recompute_duration(self) -> float:
        max_scene = max((s.end for s in self.scenes if s.enabled), default=0.0)
        max_sub = max((s.end for s in self.subtitles), default=0.0)
        self.duration_sec = round(max(self.duration_sec, max_scene, max_sub, 0.5), 3)
        return self.duration_sec


def default_tracks() -> list[TimelineTrack]:
    return [
        TimelineTrack(id="trk_video", name="Video", kind="video", order=0),
        TimelineTrack(id="trk_images", name="Images", kind="image", order=1),
        TimelineTrack(id="trk_graphics", name="Graphics", kind="graphics", order=2),
        TimelineTrack(id="trk_text", name="Text", kind="text", order=3),
        TimelineTrack(id="trk_subtitles", name="Captions", kind="subtitles", order=4),
        TimelineTrack(id="trk_audio", name="Audio / SFX", kind="audio", order=5),
    ]


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_theme_hash(theme: ThemeConfig) -> str:
    return hashlib.sha256(canonical_json(theme.model_dump()).encode("utf-8")).hexdigest()[:16]


def compute_scene_hash(
    scene: SceneItem,
    theme: ThemeConfig,
    *,
    width: int,
    height: int,
    fps: float,
    quality_tier: str = "final",
    renderer_backend: str = "pillow",
) -> str:
    """
    Deterministic content-addressed hash for a single scene.
    Changing ANY content, style, transform, animation, theme, resolution, quality tier,
    or renderer invalidates ONLY the affected scene cache entry.
    """
    payload = {
        "schema_version": SCHEMA_VERSION,
        "renderer": renderer_backend,
        "quality_tier": quality_tier,
        "width": int(width),
        "height": int(height),
        "fps": round(float(fps), 2),
        "theme": theme.model_dump(),
        "scene": scene.model_dump(exclude={"label"}),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:32]


def legacy_events_to_composition(
    *,
    title: str,
    width: int,
    height: int,
    fps: float,
    duration_sec: float,
    theme_dict: dict[str, Any],
    events: list[dict[str, Any]],
    transcript: dict[str, Any] | None = None,
    sfx_events: list[tuple[float, Any, float]] | None = None,
    source_name: str = "",
    renderer_backend: str = "pillow",
    metadata: dict[str, Any] | None = None,
) -> Composition:
    """Convert auto_editor.py's rendered event timeline into a reusable Composition JSON."""
    theme = ThemeConfig(
        id=str(theme_dict.get("id") or "d01_braun_swiss_orange"),
        name=str(theme_dict.get("name") or "Braun Swiss Orange"),
        bg_color=str(theme_dict.get("bg") or "#F3F4F7"),
        card_color=str(theme_dict.get("card") or "#FFFFFF"),
        ink_color=str(theme_dict.get("ink") or "#11151C"),
        muted_color=str(theme_dict.get("muted") or "#646B78"),
        accent_color=str(theme_dict.get("accent") or "#FF5500"),
        grid_style=theme_dict.get("style") if theme_dict.get("style") in {"grid", "blueprint", "dots", "none"} else "grid",
        card_style=(
            "brutalist"
            if theme_dict.get("hard_shadow")
            else ("bordered" if int(theme_dict.get("border_w") or 0) > 0 else "elevated")
        ),
    )

    scenes: list[SceneItem] = [
        SceneItem(
            id="sc_base_video",
            track_id="trk_video",
            type="video_clip",
            label=source_name or "Main Video",
            start=0.0,
            end=max(0.5, round(duration_sec, 3)),
            asset_label=source_name,
            transform=TransformConfig(x=0.5, y=0.5, scale=1.0, z_index=0),
            animation=AnimationConfig(enter="none", exit="none", easing="linear", enter_duration_sec=0.0, exit_duration_sec=0.0),
        )
    ]

    for idx, ev in enumerate(events):
        kind = ev.get("kind") or "lower_third"
        st = max(0.0, float(ev.get("start") or 0.0))
        en = max(st + 0.5, float(ev.get("end") or (st + 2.5)))

        if kind == "lower_third":
            scenes.append(
                SceneItem(
                    id=f"sc_ev_{idx+1}",
                    track_id="trk_text",
                    type="lower_third",
                    label=str(ev.get("text") or "Callout")[:40],
                    start=st,
                    end=en,
                    headline=str(ev.get("text") or ""),
                    transform=TransformConfig(x=0.25, y=0.84, scale=1.0, z_index=30),
                    animation=AnimationConfig(enter="slide_up", exit="fade", easing="ease_out_expo"),
                )
            )
        elif kind == "pip_broll":
            bp = str(ev.get("broll_path") or "")
            scenes.append(
                SceneItem(
                    id=f"sc_ev_{idx+1}",
                    track_id="trk_graphics",
                    type="broll_scene",
                    label=f"B-Roll {idx+1}",
                    start=st,
                    end=en,
                    asset_path=bp or None,
                    asset_label=str(ev.get("broll_label") or ""),
                    transform=TransformConfig(x=0.5, y=0.5, scale=1.0, z_index=15),
                    animation=AnimationConfig(enter="morph_pip", exit="morph_pip", easing="ease_in_out_cubic", enter_duration_sec=0.4, exit_duration_sec=0.4),
                    style=StyleOverrides(pip_side=ev.get("pip_side") if ev.get("pip_side") in {"left", "right"} else "left"),
                )
            )
        else:
            variant = str(ev.get("variant") or "kinetic_title")
            valid_variants = {
                "kinetic_title", "callout_card", "metric_pulse", "checklist_card",
                "product_reveal", "infographic_bar", "cinematic_caption",
            }
            stype: SceneType = variant if variant in valid_variants else "kinetic_title"  # type: ignore[assignment]
            bars_raw = ev.get("bars") or []
            bars = [
                BarDatum(label=str(b.get("label") or ""), value=float(b.get("value") or 0.0), color=b.get("color"))
                for b in bars_raw
                if isinstance(b, dict)
            ]
            scenes.append(
                SceneItem(
                    id=f"sc_ev_{idx+1}",
                    track_id="trk_graphics",
                    type=stype,
                    label=str(ev.get("headline") or ev.get("metric_text") or stype.replace("_", " ").title())[:40],
                    start=st,
                    end=en,
                    headline=str(ev.get("headline") or ""),
                    subtext=str(ev.get("subtext") or ""),
                    metric_text=str(ev.get("metric_text") or ""),
                    progress_val=float(ev.get("progress_val") if ev.get("progress_val") is not None else 0.78),
                    items=[str(x) for x in (ev.get("items") or [])],
                    bars=bars,
                    transform=TransformConfig(x=0.5, y=0.46, scale=1.0, z_index=20),
                    animation=AnimationConfig(enter="morph_pip", exit="morph_pip", easing="ease_out_expo", enter_duration_sec=0.4, exit_duration_sec=0.4),
                    style=StyleOverrides(pip_side=ev.get("pip_side") if ev.get("pip_side") in {"left", "right"} else "right"),
                )
            )

    if sfx_events:
        for idx, item in enumerate(sfx_events):
            try:
                t_sec, path_obj, gain_db = item
                scenes.append(
                    SceneItem(
                        id=f"sc_sfx_{idx+1}",
                        track_id="trk_audio",
                        type="audio_sfx",
                        label=str(getattr(path_obj, "stem", path_obj))[:40],
                        start=max(0.0, float(t_sec)),
                        end=max(0.0, float(t_sec)) + 0.6,
                        asset_path=str(path_obj),
                        volume_db=max(-48.0, min(12.0, float(gain_db))),
                        transform=TransformConfig(z_index=5),
                    )
                )
            except Exception:
                continue

    subtitles: list[SubtitleCue] = []
    if transcript and isinstance(transcript.get("segments"), list):
        for idx, seg in enumerate(transcript["segments"]):
            txt = str(seg.get("text") or "").strip()
            if not txt:
                continue
            subtitles.append(
                SubtitleCue(
                    id=f"sub_{idx+1}",
                    start=max(0.0, float(seg.get("start") or 0.0)),
                    end=max(float(seg.get("start") or 0.0) + 0.4, float(seg.get("end") or 0.5)),
                    text=txt,
                    words=list(seg.get("words") or []),
                )
            )

    return Composition(
        title=title or source_name or "Untitled Composition",
        width=width,
        height=height,
        fps=fps,
        duration_sec=round(max(duration_sec, 0.5), 3),
        renderer_backend=renderer_backend,
        theme=theme,
        tracks=default_tracks(),
        scenes=scenes,
        subtitles=subtitles,
        metadata=dict(metadata or {}),
    )


def composition_to_legacy_events(comp: Composition) -> list[dict[str, Any]]:
    """Convert editable Composition scenes back into renderer-friendly event dicts."""
    out: list[dict[str, Any]] = []
    hidden_tracks = {t.id for t in comp.tracks if t.hidden}
    for s in comp.sorted_scenes(enabled_only=True):
        if s.track_id in hidden_tracks or s.type in {"video_clip", "audio_sfx", "subtitle"}:
            continue
        if s.type == "lower_third":
            out.append({
                "kind": "lower_third",
                "scene_id": s.id,
                "start": s.start,
                "end": s.end,
                "text": s.headline or s.subtext,
                "style": s.style.model_dump(),
                "transform": s.transform.model_dump(),
            })
        elif s.type == "broll_scene":
            out.append({
                "kind": "pip_broll",
                "scene_id": s.id,
                "start": s.start,
                "end": s.end,
                "broll_path": s.asset_path or "",
                "pip_side": s.style.pip_side if s.style.pip_side in {"left", "right"} else "left",
                "style": s.style.model_dump(),
                "transform": s.transform.model_dump(),
            })
        else:
            out.append({
                "kind": "pip_graphic",
                "scene_id": s.id,
                "variant": s.type,
                "start": s.start,
                "end": s.end,
                "headline": s.headline,
                "subtext": s.subtext,
                "metric_text": s.metric_text,
                "progress_val": s.progress_val,
                "items": s.items,
                "bars": [b.model_dump() for b in s.bars],
                "pip_side": s.style.pip_side if s.style.pip_side in {"left", "right"} else "right",
                "style": s.style.model_dump(),
                "transform": s.transform.model_dump(),
            })
    return out
