"""
Default CPU-only Pillow + NumPy + FFmpeg rendering backend.

Wraps the existing motion_graphics.py implementation and extends it with
JSON-configurable scene types:
- product_reveal (minimal product showcase card with accent sweep & headline)
- infographic_bar (animated horizontal comparison bars from JSON BarDatum list)
- cinematic_caption (widescreen editorial subtitle/statement plate)
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from motion_graphics import (
    _draw_rounded_card,
    _load_font,
    _wrap_text,
    build_grid_canvas,
    build_theme_dict_from_custom,
    ease_out_cubic,
    ease_out_expo,
    hex_rgb,
    register_custom_theme,
    render_graphic_frame,
    render_lower_third_overlay,
    sanitize_title,
)
from renderers.base import RendererBackend, RenderResult
from scene_schema import SceneItem, ThemeConfig


def _ensure_theme_registered(theme: ThemeConfig) -> str:
    """Register any inline ThemeConfig dynamically so edited theme colors render immediately."""
    tid = theme.id if theme.id.startswith("cmp_") else f"cmp_{theme.id}"
    register_custom_theme(
        tid,
        {
            "name": theme.name,
            "bg_color": theme.bg_color,
            "card_color": theme.card_color,
            "ink_color": theme.ink_color,
            "accent_color": theme.accent_color,
            "grid_style": theme.grid_style,
            "card_style": theme.card_style,
        },
    )
    return tid


def _render_product_reveal(
    grid_bg: Image.Image,
    theme_dict: dict[str, Any],
    scene: SceneItem,
    t_norm: float,
) -> Image.Image:
    w, h = grid_bg.size
    frame = grid_bg.convert("RGBA").copy()
    is_vertical = h > w

    enter = ease_out_expo(min(1.0, t_norm / 0.28))
    bar_anim = ease_out_cubic(max(0.0, min(1.0, (t_norm - 0.08) / 0.34)))
    exit_fade = 1.0 - max(0.0, (t_norm - 0.86) / 0.14)
    alpha = max(0.0, min(1.0, enter * exit_fade))

    card_rgb = hex_rgb(scene.style.bg_color or theme_dict["card"])
    ink = hex_rgb(scene.style.color or theme_dict["ink"])
    muted = hex_rgb(theme_dict["muted"])
    accent = hex_rgb(scene.style.accent_color or theme_dict["accent"])

    card_w = int(w * (0.84 if is_vertical else 0.62) * min(1.25, max(0.65, scene.transform.scale)))
    card_h = int(h * (0.34 if is_vertical else 0.50) * min(1.25, max(0.65, scene.transform.scale)))
    cx = int(w * scene.transform.x)
    cy = int(h * scene.transform.y) + int((1.0 - enter) * h * 0.05)
    x1, y1 = cx - card_w // 2, cy - card_h // 2
    x2, y2 = x1 + card_w, y1 + card_h
    rad = scene.style.border_radius if scene.style.border_radius is not None else max(18, round(min(w, h) * 0.028))

    _draw_rounded_card(frame, (x1, y1, x2, y2), radius=rad, fill_rgb=card_rgb, theme=theme_dict, alpha=alpha)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pad = int(card_w * 0.08)

    # Animated geometric reveal frame / accent stripe
    stripe_w = max(8, int((card_w - pad * 2) * bar_anim))
    d.rounded_rectangle((x1 + pad, y1 + int(card_h * 0.15), x1 + pad + stripe_w, y1 + int(card_h * 0.15) + 6), radius=3, fill=accent + (int(255 * alpha),))

    # Optional visual swatch / asset block
    box_d = int(min(card_w, card_h) * 0.34)
    bx1 = x2 - pad - box_d
    by1 = y1 + (card_h - box_d) // 2 + int((1.0 - enter) * 18)
    d.rounded_rectangle((bx1, by1, bx1 + box_d, by1 + box_d), radius=max(14, rad // 2), fill=accent + (int(26 * alpha),), outline=accent + (int(190 * alpha),), width=3)

    if scene.asset_path and Path(scene.asset_path).is_file():
        try:
            img = Image.open(scene.asset_path).convert("RGBA")
            img.thumbnail((box_d - 12, box_d - 12))
            ix = bx1 + (box_d - img.width) // 2
            iy = by1 + (box_d - img.height) // 2
            layer.alpha_composite(img, (ix, iy))
        except Exception:
            pass
    else:
        dot_r = max(12, int(box_d * 0.18 * (0.6 + 0.4 * bar_anim)))
        mcx, mcy = bx1 + box_d // 2, by1 + box_d // 2
        d.ellipse((mcx - dot_r, mcy - dot_r, mcx + dot_r, mcy + dot_r), fill=accent + (int(235 * alpha),))

    fsize = scene.style.font_size or max(36, round(min(w, h) * (0.060 if is_vertical else 0.068)))
    title_font = _load_font(fsize, bold=True)
    sub_font = _load_font(max(18, int(fsize * 0.46)), bold=False)

    title = sanitize_title(scene.headline) or "Product Reveal"
    max_tw = max(120, bx1 - (x1 + pad) - 24)
    lines = _wrap_text(d, title, title_font, max_tw)
    ty = y1 + int(card_h * 0.30)
    for ln in lines[:2]:
        d.text((x1 + pad, ty), ln, font=title_font, fill=ink + (int(255 * alpha),))
        ty += int(fsize * 1.15)
    if scene.subtext:
        d.text((x1 + pad, min(y2 - pad, ty + 10)), sanitize_title(scene.subtext)[:70], font=sub_font, fill=muted + (int(235 * alpha),))

    frame.alpha_composite(layer)
    return frame


def _render_infographic_bar(
    grid_bg: Image.Image,
    theme_dict: dict[str, Any],
    scene: SceneItem,
    t_norm: float,
) -> Image.Image:
    w, h = grid_bg.size
    frame = grid_bg.convert("RGBA").copy()
    is_vertical = h > w

    enter = ease_out_expo(min(1.0, t_norm / 0.24))
    exit_fade = 1.0 - max(0.0, (t_norm - 0.87) / 0.13)
    alpha = max(0.0, min(1.0, enter * exit_fade))

    card_rgb = hex_rgb(scene.style.bg_color or theme_dict["card"])
    ink = hex_rgb(scene.style.color or theme_dict["ink"])
    muted = hex_rgb(theme_dict["muted"])
    accent = hex_rgb(scene.style.accent_color or theme_dict["accent"])

    bars = scene.bars or [
        {"label": "Before", "value": 35.0, "color": None},
        {"label": "After", "value": 88.0, "color": None},
    ]
    parsed_bars = []
    for b in bars[:6]:
        if isinstance(b, dict):
            parsed_bars.append((str(b["label"]), float(b["value"]), b.get("color")))
        else:
            parsed_bars.append((b.label, float(b.value), b.color))
    max_val = max((v for _, v, _ in parsed_bars), default=1.0) or 1.0

    card_w = int(w * (0.86 if is_vertical else 0.62))
    card_h = int(h * (0.38 if is_vertical else 0.56))
    cx = int(w * scene.transform.x)
    cy = int(h * scene.transform.y) + int((1.0 - enter) * h * 0.04)
    x1, y1 = cx - card_w // 2, cy - card_h // 2
    x2, y2 = x1 + card_w, y1 + card_h
    rad = max(18, round(min(w, h) * 0.025))
    _draw_rounded_card(frame, (x1, y1, x2, y2), radius=rad, fill_rgb=card_rgb, theme=theme_dict, alpha=alpha)

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pad = int(card_w * 0.08)

    head_size = scene.style.font_size or max(30, round(min(w, h) * (0.048 if is_vertical else 0.056)))
    lbl_size = max(16, int(head_size * 0.44))
    head_font = _load_font(head_size, bold=True)
    lbl_font = _load_font(lbl_size, bold=True)
    val_font = _load_font(lbl_size, bold=False)

    d.text((x1 + pad, y1 + int(card_h * 0.10)), sanitize_title(scene.headline) or "Comparison", font=head_font, fill=ink + (int(255 * alpha),))

    top_y = y1 + int(card_h * 0.30)
    avail_h = int(card_h * 0.58)
    row_h = avail_h // max(1, len(parsed_bars))
    bar_track_x1 = x1 + pad
    bar_track_x2 = x2 - pad
    track_w = max(80, bar_track_x2 - bar_track_x1)
    bar_h = max(12, int(row_h * 0.32))

    for i, (label, val, custom_col) in enumerate(parsed_bars):
        row_t = max(0.0, min(1.0, (t_norm - 0.08 - i * 0.10) / 0.34))
        re_val = ease_out_expo(row_t)
        ry = top_y + i * row_h
        d.text((bar_track_x1, ry), label, font=lbl_font, fill=ink + (int(255 * alpha),))
        v_txt = f"{val * re_val:.0f}" if float(val).is_integer() else f"{val * re_val:.1f}"
        vbb = d.textbbox((0, 0), v_txt, font=val_font)
        d.text((bar_track_x2 - (vbb[2] - vbb[0]), ry), v_txt, font=val_font, fill=muted + (int(255 * alpha),))
        by = ry + lbl_size + 10
        d.rounded_rectangle((bar_track_x1, by, bar_track_x2, by + bar_h), radius=bar_h // 2, fill=ink + (int(22 * alpha),))
        fill_col = hex_rgb(custom_col) if custom_col else accent
        fw = max(bar_h, int(track_w * (val / max_val) * re_val))
        d.rounded_rectangle((bar_track_x1, by, bar_track_x1 + fw, by + bar_h), radius=bar_h // 2, fill=fill_col + (int(255 * alpha),))

    frame.alpha_composite(layer)
    return frame


def _render_cinematic_caption(
    grid_bg: Image.Image,
    theme_dict: dict[str, Any],
    scene: SceneItem,
    t_norm: float,
) -> Image.Image:
    w, h = grid_bg.size
    frame = grid_bg.convert("RGBA").copy()
    enter = ease_out_expo(min(1.0, t_norm / 0.28))
    exit_fade = 1.0 - max(0.0, (t_norm - 0.85) / 0.15)
    alpha = max(0.0, min(1.0, enter * exit_fade))

    ink = hex_rgb(scene.style.color or theme_dict["ink"])
    accent = hex_rgb(scene.style.accent_color or theme_dict["accent"])
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    fsize = scene.style.font_size or max(42, round(min(w, h) * 0.082))
    font = _load_font(fsize, bold=True)
    text = sanitize_title(scene.headline) or "Cinematic Caption"
    lines = _wrap_text(d, text, font, int(w * 0.78))
    line_h = int(fsize * 1.16)
    total_h = line_h * len(lines)
    cy = int(h * scene.transform.y) - total_h // 2 + int((1.0 - enter) * 28)

    for i, ln in enumerate(lines[:3]):
        bb = d.textbbox((0, 0), ln, font=font)
        lw = bb[2] - bb[0]
        lx = int(w * scene.transform.x) - lw // 2
        d.text((lx, cy + i * line_h), ln, font=font, fill=ink + (int(255 * alpha),))

    rule_w = max(24, int(w * 0.14 * enter))
    ry = cy + total_h + 18
    rcx = int(w * scene.transform.x)
    d.rounded_rectangle((rcx - rule_w // 2, ry, rcx + rule_w // 2, ry + 6), radius=3, fill=accent + (int(255 * alpha),))
    frame.alpha_composite(layer)
    return frame


class PillowRenderer(RendererBackend):
    name = "pillow"
    display_name = "Pillow + NumPy (CPU)"
    description = "Zero-browser, deterministic CPU motion graphics renderer (default)."

    def is_available(self) -> bool:
        return True

    def render_scene_frame(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        width: int,
        height: int,
        t_norm: float,
        base_override: Image.Image | None = None,
    ) -> Image.Image:
        t_norm = max(0.0, min(1.0, float(t_norm)))
        tid = _ensure_theme_registered(theme)
        grid_bg = base_override if base_override is not None else build_grid_canvas(width, height, tid)
        theme_dict = build_theme_dict_from_custom(
            {
                "name": theme.name,
                "bg_color": scene.style.bg_color or theme.bg_color,
                "card_color": theme.card_color,
                "ink_color": scene.style.color or theme.ink_color,
                "accent_color": scene.style.accent_color or theme.accent_color,
                "grid_style": theme.grid_style,
                "card_style": theme.card_style,
            }
        )

        if scene.type == "lower_third":
            base = grid_bg.convert("RGBA").copy()
            ov = render_lower_third_overlay(width, height, tid, scene.headline or scene.subtext or "Callout", t_norm)
            base.alpha_composite(ov)
            return base

        if scene.type == "product_reveal":
            return _render_product_reveal(grid_bg, theme_dict, scene, t_norm)

        if scene.type == "infographic_bar":
            return _render_infographic_bar(grid_bg, theme_dict, scene, t_norm)

        if scene.type == "cinematic_caption":
            return _render_cinematic_caption(grid_bg, theme_dict, scene, t_norm)

        if scene.type == "shape_overlay":
            base = grid_bg.convert("RGBA").copy()
            layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            d = ImageDraw.Draw(layer)
            fill_col = hex_rgb(scene.style.bg_color or scene.style.accent_color or theme.accent_color)
            out_col = hex_rgb(scene.style.outline_color or theme.ink_color) if (scene.style.outline_width or 0) > 0 else None
            ow = max(0, int(scene.style.outline_width or 0))
            op = max(0, min(255, int(round(scene.transform.opacity * 255))))
            sc = max(0.15, min(3.0, float(scene.transform.scale)))
            cx = int(width * scene.transform.x)
            cy = int(height * scene.transform.y)
            skind = scene.style.shape_kind or "rect"
            if skind == "circle":
                r = max(12, int(min(width, height) * 0.16 * sc))
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill_col + (op,), outline=(out_col + (op,)) if out_col else None, width=ow)
            elif skind == "line":
                lw = max(24, int(width * 0.42 * sc))
                lh = max(4, int(10 * sc))
                d.rounded_rectangle((cx - lw // 2, cy - lh // 2, cx + lw // 2, cy + lh // 2), radius=lh // 2, fill=fill_col + (op,))
            elif skind == "frame":
                fw = max(60, int(width * 0.60 * sc))
                fh = max(60, int(height * 0.48 * sc))
                rad = scene.style.border_radius if scene.style.border_radius is not None else 20
                d.rounded_rectangle((cx - fw // 2, cy - fh // 2, cx + fw // 2, cy + fh // 2), radius=rad, fill=None, outline=fill_col + (op,), width=max(4, ow or 8))
            elif skind == "pill":
                pw = max(60, int(width * 0.36 * sc))
                ph = max(28, int(height * 0.11 * sc))
                d.rounded_rectangle((cx - pw // 2, cy - ph // 2, cx + pw // 2, cy + ph // 2), radius=ph // 2, fill=fill_col + (op,), outline=(out_col + (op,)) if out_col else None, width=ow)
            else:
                rw = max(40, int(width * 0.42 * sc))
                rh = max(40, int(height * 0.28 * sc))
                rad = scene.style.border_radius if scene.style.border_radius is not None else 18
                d.rounded_rectangle((cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2), radius=rad, fill=fill_col + (op,), outline=(out_col + (op,)) if out_col else None, width=ow)
            base.alpha_composite(layer)
            return base

        if scene.type == "image_overlay" and scene.asset_path and Path(scene.asset_path).is_file():
            base = grid_bg.convert("RGBA").copy()
            try:
                img = Image.open(scene.asset_path).convert("RGBA")
                box_w = max(32, int(width * 0.72 * max(0.15, min(2.5, scene.transform.scale))))
                box_h = max(32, int(height * 0.72 * max(0.15, min(2.5, scene.transform.scale))))
                fit = scene.style.image_fit or "contain"
                if fit == "stretch":
                    img = img.resize((box_w, box_h), Image.Resampling.LANCZOS)
                elif fit == "cover":
                    ratio = max(box_w / max(1, img.width), box_h / max(1, img.height))
                    nw, nh = max(box_w, int(round(img.width * ratio))), max(box_h, int(round(img.height * ratio)))
                    img = img.resize((nw, nh), Image.Resampling.LANCZOS)
                    left = (nw - box_w) // 2
                    top = (nh - box_h) // 2
                    img = img.crop((left, top, left + box_w, top + box_h))
                else:
                    img.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)
                if scene.transform.opacity < 0.99:
                    alpha_ch = img.getchannel("A").point(lambda a: int(a * max(0.0, min(1.0, scene.transform.opacity))))
                    img.putalpha(alpha_ch)
                if scene.style.border_radius and scene.style.border_radius > 0:
                    rmask = Image.new("L", img.size, 0)
                    ImageDraw.Draw(rmask).rounded_rectangle((0, 0, img.width, img.height), radius=int(scene.style.border_radius), fill=255)
                    cur_a = img.getchannel("A")
                    img.putalpha(Image.fromarray(np.minimum(np.asarray(cur_a), np.asarray(rmask))))
                ix = int(width * scene.transform.x) - img.width // 2
                iy = int(height * scene.transform.y) - img.height // 2
                base.alpha_composite(img, (ix, iy))
            except Exception:
                pass
            return base

        # Built-in motion_graphics.py variants: kinetic_title, callout_card, metric_pulse, checklist_card
        variant = scene.type if scene.type in {"kinetic_title", "callout_card", "metric_pulse", "checklist_card"} else "kinetic_title"
        return render_graphic_frame(
            grid_bg=grid_bg,
            theme_id=tid,
            headline=scene.headline or scene.label or "In Focus",
            metric_text=scene.metric_text,
            t_norm=t_norm,
            variant=variant,
            progress_val=scene.progress_val,
            items=scene.items or None,
        )

    def render_scene_clip(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        preset: str = "ultrafast",
        crf: str = "24",
        cancel_event: threading.Event | None = None,
    ) -> RenderResult:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        dur = max(0.5, float(scene.duration))
        total_frames = max(2, int(round(dur * fps)))

        tmp_out = output_path.with_suffix(".tmp.mp4")
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{width}x{height}", "-r", f"{fps:.2f}",
            "-i", "pipe:0",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(tmp_out),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for idx in range(total_frames):
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    proc.wait(timeout=3)
                    tmp_out.unlink(missing_ok=True)
                    raise RuntimeError("Render cancelled by user")
                t_norm = idx / max(1, total_frames - 1)
                frame = self.render_scene_frame(scene, theme, width=width, height=height, t_norm=t_norm)
                arr = np.asarray(frame.convert("RGB"), dtype=np.uint8)
                if proc.stdin:
                    proc.stdin.write(arr.tobytes())
            if proc.stdin:
                proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
            rc = proc.wait()
            if rc != 0:
                tmp_out.unlink(missing_ok=True)
                raise RuntimeError(f"Pillow scene FFmpeg encode failed: {err.strip()[-400:]}")
            tmp_out.replace(output_path)
        finally:
            if tmp_out.exists():
                tmp_out.unlink(missing_ok=True)

        return RenderResult(
            output_path=output_path,
            renderer_used=self.name,
            cache_hit=False,
            duration_sec=dur,
            width=width,
            height=height,
        )
