"""
Programmatic light-theme motion graphics generator for Video Studio.

Reads exact design tokens from Styles folder used in the video/_design_recipes.json
and renders razor-sharp, anti-bloat animated cards (RGBA/RGB frames) using Pillow + NumPy.
Works identically on macOS and Linux/ARM64 Docker EC2 with zero headless-browser overhead.

Hard visual rules enforced:
- NO top pill badges or metadata eyebrows
- NO HUD bars, corner stamps, or branding bars
- NO '//' separators
- 60%-70% open light-grid breathing room
- Smooth non-linear easeOutCubic / easeOutExpo / spring motion (never linear)
"""

from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Default fallback palettes mirroring _design_recipes.json
THEMES: dict[str, dict] = {
    "d01_braun_swiss_orange": {
        "name": "Braun Swiss Orange",
        "bg": "#F3F4F7",
        "card": "#FFFFFF",
        "grid_major": (17, 21, 28, 17),
        "grid_minor": (17, 21, 28, 7),
        "ink": "#11151C",
        "muted": "#646B78",
        "accent": "#FF5500",
        "grid_step": 96,
        "minor_step": 24,
        "style": "grid",
        "border_w": 0,
        "hard_shadow": False,
    },
    "d02_vercel_blueprint_cobalt": {
        "name": "Vercel Blueprint Cobalt",
        "bg": "#FAFAFA",
        "card": "#FFFFFF",
        "grid_major": (9, 9, 11, 11),
        "grid_minor": (9, 9, 11, 0),
        "dot": (200, 200, 208, 255),
        "ink": "#09090B",
        "muted": "#71717A",
        "accent": "#0055FF",
        "grid_step": 72,
        "minor_step": 0,
        "style": "blueprint",
        "border_w": 0,
        "hard_shadow": False,
    },
    "d03_warm_editorial_paper": {
        "name": "Warm Editorial Paper",
        "bg": "#FBF8F3",
        "card": "#FFFDF9",
        "grid_major": (28, 25, 23, 14),
        "grid_minor": (28, 25, 23, 0),
        "ink": "#1C1917",
        "muted": "#78716C",
        "accent": "#D94E28",
        "grid_step": 64,
        "minor_step": 0,
        "style": "grid",
        "border_w": 0,
        "hard_shadow": False,
    },
    "d04_frosted_ice_glass": {
        "name": "Frosted Ice Glass",
        "bg": "#EEF4FA",
        "card": "#FFFFFF",
        "grid_major": (15, 23, 42, 11),
        "grid_minor": (15, 23, 42, 0),
        "ink": "#0F172A",
        "muted": "#64748B",
        "accent": "#0284C7",
        "grid_step": 48,
        "minor_step": 0,
        "style": "grid",
        "border_w": 2,
        "hard_shadow": False,
    },
    "d05_neo_brutalist_zine": {
        "name": "Neo-Brutalist Zine",
        "bg": "#F7F7F2",
        "card": "#FFE600",
        "grid_major": (17, 17, 17, 0),
        "grid_minor": (17, 17, 17, 0),
        "dot": (189, 189, 178, 255),
        "ink": "#111111",
        "muted": "#3F3F46",
        "accent": "#059669",
        "grid_step": 36,
        "minor_step": 0,
        "style": "dots",
        "border_w": 5,
        "hard_shadow": True,
    },
    "d07_emerald_quant_telemetry": {
        "name": "Emerald Telemetry",
        "bg": "#F8FAFC",
        "card": "#FFFFFF",
        "grid_major": (15, 23, 42, 14),
        "grid_minor": (15, 23, 42, 0),
        "ink": "#0F172A",
        "muted": "#64748B",
        "accent": "#059669",
        "grid_step": 64,
        "minor_step": 0,
        "style": "grid",
        "border_w": 0,
        "hard_shadow": False,
    },
    "d08_swiss_kinetic_limestone": {
        "name": "Swiss Limestone",
        "bg": "#F2F2EE",
        "card": "#FFFFFF",
        "grid_major": (17, 17, 17, 19),
        "grid_minor": (17, 17, 17, 0),
        "ink": "#111111",
        "muted": "#6E6E6A",
        "accent": "#E62E2D",
        "grid_step": 120,
        "minor_step": 0,
        "style": "grid",
        "border_w": 0,
        "hard_shadow": False,
    },
}


_CUSTOM_THEMES_REGISTRY: dict[str, dict] = {}


def _is_dark_rgb(rgb: tuple[int, int, int]) -> bool:
    return (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) < 128.0


def build_theme_dict_from_custom(row: dict) -> dict:
    """Convert a saved user_styles DB row into a renderer theme dictionary (light or dark!)."""
    bg = row.get("bg_color") or row.get("bg") or "#F3F4F7"
    card = row.get("card_color") or row.get("card") or "#FFFFFF"
    ink = row.get("ink_color") or row.get("ink") or "#11151C"
    accent = row.get("accent_color") or row.get("accent") or "#FF5500"
    grid_style = row.get("grid_style") or "grid"
    card_style = row.get("card_style") or "elevated"

    bg_rgb = hex_rgb(bg)
    is_dark = _is_dark_rgb(bg_rgb)
    line_base = (255, 255, 255) if is_dark else (17, 21, 28)
    ink_rgb = hex_rgb(ink)
    muted_rgb = (
        int(ink_rgb[0] * 0.65 + bg_rgb[0] * 0.35),
        int(ink_rgb[1] * 0.65 + bg_rgb[1] * 0.35),
        int(ink_rgb[2] * 0.65 + bg_rgb[2] * 0.35),
    )
    muted_hex = f"#{muted_rgb[0]:02x}{muted_rgb[1]:02x}{muted_rgb[2]:02x}"

    return {
        "name": row.get("name") or "Custom Style",
        "bg": bg,
        "card": card,
        "grid_major": line_base + (20 if grid_style in ("grid", "blueprint") else 0,),
        "grid_minor": line_base + (8 if grid_style == "grid" else 0,),
        "dot": line_base + (48 if is_dark else 65,),
        "ink": ink,
        "muted": muted_hex,
        "accent": accent,
        "grid_step": 72 if grid_style == "blueprint" else (36 if grid_style == "dots" else 88),
        "minor_step": 24 if grid_style == "grid" else 0,
        "style": grid_style,
        "border_w": 5 if card_style == "brutalist" else (2 if card_style == "bordered" else 0),
        "hard_shadow": card_style == "brutalist",
        "is_dark": is_dark,
    }


def register_custom_theme(theme_id: str, row: dict | None) -> None:
    if row is None:
        _CUSTOM_THEMES_REGISTRY.pop(theme_id, None)
    else:
        _CUSTOM_THEMES_REGISTRY[theme_id] = build_theme_dict_from_custom(row)


def get_theme(theme_id: str) -> dict:
    if theme_id in _CUSTOM_THEMES_REGISTRY:
        return _CUSTOM_THEMES_REGISTRY[theme_id]
    return THEMES.get(theme_id, THEMES["d01_braun_swiss_orange"])


def extract_palette_from_image(image_path: Path) -> dict:
    """
    Zero-credit dominant color extractor for uploaded style reference images.
    Returns suggested {'bg_color', 'card_color', 'ink_color', 'accent_color'}.
    """
    img = Image.open(image_path).convert("RGB")
    img.thumbnail((240, 240))
    quant = img.quantize(colors=8, method=Image.Quantize.MEDIANCUT).convert("RGB")
    counts = sorted(quant.getcolors(maxcolors=240 * 240) or [], key=lambda x: -x[0])
    if not counts:
        return {"bg_color": "#F3F4F7", "card_color": "#FFFFFF", "ink_color": "#11151C", "accent_color": "#FF5500"}

    def _to_hex(rgb: tuple[int, int, int]) -> str:
        return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"

    def _lum(rgb: tuple[int, int, int]) -> float:
        return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]

    def _sat(rgb: tuple[int, int, int]) -> float:
        hi, lo = max(rgb), min(rgb)
        return (hi - lo) / max(1, hi)

    bg_rgb = counts[0][1]
    is_dark = _lum(bg_rgb) < 128.0

    # Pick highest-saturation *visible* color (avoid near-black/near-white colors looking saturated)
    def _dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
        return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5

    accent_cands = [
        rgb for _, rgb in counts
        if _sat(rgb) > 0.30 and max(rgb) >= 110 and _lum(rgb) < 235 and _dist(rgb, bg_rgb) > 55
    ]
    accent_rgb = max(accent_cands, key=lambda r: _sat(r) * (max(r) / 255.0)) if accent_cands else ((255, 85, 0) if not is_dark else (245, 158, 11))

    if is_dark:
        card_rgb = tuple(min(255, c + 18) for c in bg_rgb)
        ink_rgb = (244, 246, 250)
    else:
        card_rgb = (255, 255, 255)
        ink_rgb = (17, 21, 28)

    return {
        "bg_color": _to_hex(bg_rgb),
        "card_color": _to_hex(card_rgb),
        "ink_color": _to_hex(ink_rgb),
        "accent_color": _to_hex(accent_rgb),
    }


def list_themes() -> list[dict]:
    return [
        {"id": tid, "name": t["name"], "bg": t["bg"], "accent": t["accent"], "ink": t["ink"]}
        for tid, t in THEMES.items()
    ]


def hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def ease_out_expo(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 if t >= 1.0 else 1.0 - (2.0 ** (-10.0 * t))


def ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def spring_snappy(t: float) -> float:
    t = max(0.0, min(1.0, t))
    if t == 0.0:
        return 0.0
    if t == 1.0:
        return 1.0
    return 1.0 - math.exp(-6.5 * t) * math.cos(9.5 * t)


def sanitize_title(text: str) -> str:
    """Apply capitalization & anti-bloat cleanup (avoid '//')."""
    cleaned = (text or "").replace("//", " ").strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    if cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


@lru_cache(maxsize=32)
def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Futura.ttc",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Futura.ttc",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                # Futura.ttc index 2 is Medium/Condensed-ish? index 0 is Medium, 2 is Bold
                idx = 2 if (bold and path.endswith("Futura.ttc")) else 0
                return ImageFont.truetype(path, size=size, index=idx)
            except Exception:
                try:
                    return ImageFont.truetype(path, size=size)
                except Exception:
                    continue
    return ImageFont.load_default()


def build_grid_canvas(width: int, height: int, theme_id: str) -> Image.Image:
    """Create the clean light-theme architectural grid background."""
    theme = get_theme(theme_id)
    bg_rgb = hex_rgb(theme["bg"])
    canvas = Image.new("RGBA", (width, height), bg_rgb + (255,))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    style = theme.get("style", "grid")
    step = int(theme.get("grid_step", 72))
    minor = int(theme.get("minor_step", 0))

    if style == "none":
        return canvas
    elif style == "dots":
        dot_color = theme.get("dot", (189, 189, 178, 255))
        r = max(1, round(min(width, height) / 540))
        for y in range(step // 2, height, step):
            for x in range(step // 2, width, step):
                draw.ellipse((x - r, y - r, x + r, y + r), fill=dot_color)
    else:
        if minor > 0 and theme["grid_minor"][3] > 0:
            c_min = theme["grid_minor"]
            for x in range(0, width, minor):
                draw.line([(x, 0), (x, height)], fill=c_min, width=1)
            for y in range(0, height, minor):
                draw.line([(0, y), (width, y)], fill=c_min, width=1)
        if step > 0 and theme["grid_major"][3] > 0:
            c_maj = theme["grid_major"]
            for x in range(0, width, step):
                draw.line([(x, 0), (x, height)], fill=c_maj, width=1)
            for y in range(0, height, step):
                draw.line([(0, y), (width, y)], fill=c_maj, width=1)
        if style == "blueprint":
            dot_c = theme.get("dot", (200, 200, 208, 255))
            r = 2
            for y in range(0, height, step):
                for x in range(0, width, step):
                    draw.ellipse((x - r, y - r, x + r, y + r), fill=dot_c)

    return Image.alpha_composite(canvas, overlay)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        test = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) <= max_w:
            cur = test
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines[:3]


def _draw_rounded_card(
    base: Image.Image,
    rect: tuple[int, int, int, int],
    radius: int,
    fill_rgb: tuple[int, int, int],
    theme: dict,
    alpha: float = 1.0,
) -> None:
    x1, y1, x2, y2 = rect
    w, h = base.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    if theme.get("hard_shadow"):
        off = max(6, round(min(w, h) * 0.009))
        d.rounded_rectangle(
            (x1 + off, y1 + off, x2 + off, y2 + off),
            radius=radius,
            fill=(17, 17, 17, int(255 * alpha)),
        )
    else:
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.rounded_rectangle(
            (x1, y1 + 14, x2, y2 + 14),
            radius=radius,
            fill=(17, 21, 28, int(26 * alpha)),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=22))
        base.alpha_composite(shadow)

    bw = int(theme.get("border_w", 0))
    outline = (17, 17, 17, int(255 * alpha)) if theme.get("hard_shadow") else (255, 255, 255, int(235 * alpha))
    d.rounded_rectangle(
        (x1, y1, x2, y2),
        radius=radius,
        fill=fill_rgb + (int(248 * alpha),),
        outline=outline if bw > 0 else None,
        width=bw,
    )
    base.alpha_composite(layer)


def render_graphic_frame(
    grid_bg: Image.Image,
    theme_id: str,
    headline: str,
    metric_text: str,
    t_norm: float,
    variant: str = "kinetic_title",
    progress_val: float = 0.0,
    items: list[str] | None = None,
) -> Image.Image:
    """
    Render one animation frame (RGB) on the light grid background.
    Variants:
      - 'kinetic_title':  Clean masked headline reveal + accent rule sweep
      - 'metric_pulse':   Big rolling metric/progress bar card
      - 'checklist_card': Clean animated numbered list card synced to spoken lists
      - 'callout_card':   Floating minimal card with bold 1-3 word callout
    """
    theme = get_theme(theme_id)
    w, h = grid_bg.size
    frame = grid_bg.copy()
    is_vertical = h > w

    ink = hex_rgb(theme["ink"])
    muted = hex_rgb(theme["muted"])
    accent = hex_rgb(theme["accent"])
    card_rgb = hex_rgb(theme["card"])

    enter = ease_out_expo(min(1.0, t_norm / 0.28))
    bar_anim = ease_out_cubic(max(0.0, min(1.0, (t_norm - 0.10) / 0.45)))
    exit_fade = 1.0 if t_norm < 0.88 else (1.0 - ease_in_out_cubic((t_norm - 0.88) / 0.12))
    alpha = max(0.0, min(1.0, enter * 1.15)) * exit_fade

    # Safe margins keeping center-bottom clear if circular PiP sits on bottom-right/left
    pad_x = int(w * (0.09 if is_vertical else 0.10))
    safe_right = int(w * (0.91 if is_vertical else 0.72)) if variant != "kinetic_title" else int(w * 0.84)
    y_center = int(h * (0.38 if is_vertical else 0.44))
    y_shift = int((1.0 - enter) * (h * 0.045))

    title = sanitize_title(headline)
    draw_probe = ImageDraw.Draw(frame)

    if variant == "checklist_card" and items:
        n_items = min(4, len(items))
        card_w = int(w * (0.86 if is_vertical else 0.56))
        card_h = int(h * (0.34 if is_vertical else 0.54))
        cx = int(w * (0.50 if is_vertical else 0.40))
        cy = y_center + y_shift
        x1, y1 = cx - card_w // 2, cy - card_h // 2
        x2, y2 = x1 + card_w, y1 + card_h
        _draw_rounded_card(frame, (x1, y1, x2, y2), radius=max(18, round(min(w, h) * 0.026)), fill_rgb=card_rgb, theme=theme, alpha=alpha)

        txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        td = ImageDraw.Draw(txt_layer)
        inner_pad = int(card_w * 0.08)

        head_size = max(36, round(min(w, h) * (0.056 if is_vertical else 0.062)))
        item_size = max(24, round(min(w, h) * (0.038 if is_vertical else 0.042)))
        head_font = _load_font(head_size, bold=True)
        item_font = _load_font(item_size, bold=True)
        num_font = _load_font(max(20, int(item_size * 0.72)), bold=True)

        td.text((x1 + inner_pad, y1 + int(card_h * 0.11)), title or "Checklist", font=head_font, fill=ink + (int(255 * alpha),))
        rule_y = y1 + int(card_h * 0.27)
        rule_h = max(4, round(min(w, h) * 0.005))
        td.rounded_rectangle((x1 + inner_pad, rule_y, x1 + inner_pad + int((card_w - inner_pad * 2) * bar_anim), rule_y + rule_h), radius=rule_h // 2, fill=accent + (int(255 * alpha),))

        row_top = y1 + int(card_h * 0.34)
        row_step = int((card_h * 0.56) / max(1, n_items))
        circle_d = max(32, int(item_size * 1.15))
        for idx, raw_item in enumerate(items[:n_items]):
            item_t = max(0.0, min(1.0, (t_norm - 0.12 - idx * 0.16) / 0.20))
            ie = ease_out_expo(item_t)
            ia = int(255 * ie * exit_fade)
            if ia <= 2:
                continue
            slide_x = int((1.0 - ie) * 26)
            ry = row_top + idx * row_step
            bx = x1 + inner_pad + slide_x
            td.ellipse((bx, ry + 2, bx + circle_d, ry + 2 + circle_d), fill=accent + (ia,))
            num_str = str(idx + 1)
            nbb = td.textbbox((0, 0), num_str, font=num_font)
            nw, nh = nbb[2] - nbb[0], nbb[3] - nbb[1]
            td.text((bx + (circle_d - nw) / 2 - nbb[0], ry + 2 + (circle_d - nh) / 2 - nbb[1]), num_str, font=num_font, fill=(255, 255, 255, ia))
            tx = bx + circle_d + 20
            max_item_w = (x2 - inner_pad) - tx
            label_str = sanitize_title(raw_item)
            fit_font = item_font
            fit_size = item_size
            while fit_size > 18:
                ibb = td.textbbox((0, 0), label_str, font=fit_font)
                if (ibb[2] - ibb[0]) <= max_item_w:
                    break
                fit_size -= 2
                fit_font = _load_font(fit_size, bold=True)
            td.text((tx, ry + (circle_d - fit_size) / 2 - 2), label_str, font=fit_font, fill=ink + (ia,))

        frame.alpha_composite(txt_layer)

    elif variant == "metric_pulse":
        # Minimal single-metric card with animated horizontal telemetry bar
        card_w = int(w * (0.82 if is_vertical else 0.56))
        card_h = int(h * (0.28 if is_vertical else 0.44))
        cx = int(w * (0.50 if is_vertical else 0.40))
        cy = y_center + y_shift
        x1, y1 = cx - card_w // 2, cy - card_h // 2
        x2, y2 = x1 + card_w, y1 + card_h
        _draw_rounded_card(frame, (x1, y1, x2, y2), radius=max(18, round(min(w, h) * 0.026)), fill_rgb=card_rgb, theme=theme, alpha=alpha)

        txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        td = ImageDraw.Draw(txt_layer)

        big_size = max(48, round(min(w, h) * (0.115 if is_vertical else 0.125)))
        sub_size = max(24, round(min(w, h) * (0.036 if is_vertical else 0.038)))
        big_font = _load_font(big_size, bold=True)
        sub_font = _load_font(sub_size, bold=False)

        inner_pad = int(card_w * 0.08)
        target_val = max(0.05, min(1.0, progress_val or 0.72))
        shown_pct = int(round(target_val * 100 * bar_anim))
        hero_str = metric_text if metric_text else f"{shown_pct}%"

        td.text((x1 + inner_pad, y1 + int(card_h * 0.16)), hero_str, font=big_font, fill=ink + (int(255 * alpha),))
        if title:
            td.text((x1 + inner_pad, y1 + int(card_h * 0.52)), title, font=sub_font, fill=muted + (int(255 * alpha),))

        # Minimal progress bar
        bx1 = x1 + inner_pad
        bx2 = x2 - inner_pad
        by1 = y2 - int(card_h * 0.22)
        bh = max(10, round(min(w, h) * 0.015))
        td.rounded_rectangle((bx1, by1, bx2, by1 + bh), radius=bh // 2, fill=(17, 21, 28, int(24 * alpha)))
        fill_w = max(bh, int((bx2 - bx1) * target_val * bar_anim))
        td.rounded_rectangle((bx1, by1, bx1 + fill_w, by1 + bh), radius=bh // 2, fill=accent + (int(255 * alpha),))

        frame.alpha_composite(txt_layer)

    elif variant == "callout_card":
        card_w = int(w * (0.82 if is_vertical else 0.58))
        card_h = int(h * (0.24 if is_vertical else 0.36))
        cx = int(w * (0.50 if is_vertical else 0.41))
        cy = y_center + y_shift
        x1, y1 = cx - card_w // 2, cy - card_h // 2
        x2, y2 = x1 + card_w, y1 + card_h
        _draw_rounded_card(frame, (x1, y1, x2, y2), radius=max(18, round(min(w, h) * 0.024)), fill_rgb=card_rgb, theme=theme, alpha=alpha)

        txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        td = ImageDraw.Draw(txt_layer)
        # Left vertical accent stroke (minimal, zero pill/badge clutter)
        sw = max(6, round(min(w, h) * 0.008))
        bar_h = int((card_h * 0.54) * bar_anim)
        by_top = cy - bar_h // 2
        td.rounded_rectangle((x1 + int(card_w * 0.065), by_top, x1 + int(card_w * 0.065) + sw, by_top + max(sw, bar_h)), radius=sw // 2, fill=accent + (int(255 * alpha),))

        fsize = max(38, round(min(w, h) * (0.068 if is_vertical else 0.080)))
        font = _load_font(fsize, bold=True)
        max_text_w = int(card_w * 0.78)
        lines = _wrap_text(td, title or "Key Takeaway", font, max_text_w)
        line_h = int(fsize * 1.18)
        total_h = line_h * len(lines)
        tx = x1 + int(card_w * 0.11)
        ty = cy - total_h // 2
        for i, ln in enumerate(lines):
            td.text((tx, ty + i * line_h), ln, font=font, fill=ink + (int(255 * alpha),))
        frame.alpha_composite(txt_layer)

    else:
        # 'kinetic_title': ultra-clean typographic hero on open grid + animated accent underline & focal dot
        fsize = max(48, round(min(w, h) * (0.088 if is_vertical else 0.105)))
        font = _load_font(fsize, bold=True)
        lines = _wrap_text(draw_probe, title or "In Focus", font, max(200, safe_right - pad_x))
        line_h = int(fsize * 1.12)
        total_h = line_h * len(lines)
        start_y = y_center - total_h // 2

        txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        td = ImageDraw.Draw(txt_layer)
        max_line_w = 0
        for i, ln in enumerate(lines):
            line_t = max(0.0, min(1.0, (t_norm - i * 0.06) / 0.25))
            le = ease_out_expo(line_t)
            ly = start_y + i * line_h + int((1.0 - le) * fsize * 0.45)
            la = int(255 * le * exit_fade)
            td.text((pad_x, ly), ln, font=font, fill=ink + (la,))
            bb = td.textbbox((pad_x, ly), ln, font=font)
            max_line_w = max(max_line_w, bb[2] - pad_x)

        # Crisp accent bar sweep underneath
        rule_y = start_y + total_h + max(18, round(fsize * 0.22))
        rule_h = max(6, round(min(w, h) * 0.008))
        rule_w = int(max(120, min(max_line_w, int(w * 0.48))) * bar_anim)
        td.rounded_rectangle((pad_x, rule_y, pad_x + max(rule_h, rule_w), rule_y + rule_h), radius=rule_h // 2, fill=accent + (int(255 * exit_fade),))

        # Minimal focal dot beside bar end
        if bar_anim > 0.65:
            dr = max(5, round(rule_h * 0.9))
            dx = pad_x + rule_w + dr * 2 + 6
            dy = rule_y + rule_h // 2
            dot_a = int(255 * ((bar_anim - 0.65) / 0.35) * exit_fade)
            td.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=accent + (dot_a,))

        frame.alpha_composite(txt_layer)

    return frame.convert("RGB")


def render_lower_third_overlay(
    w: int,
    h: int,
    theme_id: str,
    text: str,
    t_norm: float,
    reserve_subtitle_space: bool = False,
) -> Image.Image:
    """
    Compact, anti-bloat floating title badge (RGBA transparent overlay) for talking-head beats.
    Sits cleanly in the lower-left safe zone without covering the creator's face or subtitles.
    """
    theme = get_theme(theme_id)
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    label = sanitize_title(text)
    if not label:
        return overlay

    enter = ease_out_expo(min(1.0, t_norm / 0.22))
    exit_p = 1.0 if t_norm < 0.78 else (1.0 - ease_in_out_cubic((t_norm - 0.78) / 0.22))
    vis = max(0.0, min(1.0, enter * exit_p))
    if vis <= 0.01:
        return overlay

    is_vertical = h > w
    ink = hex_rgb(theme["ink"])
    card_rgb = hex_rgb(theme["card"])
    accent = hex_rgb(theme["accent"])

    fsize = max(24, round(min(w, h) * (0.036 if is_vertical else 0.038)))
    font = _load_font(fsize, bold=True)
    probe = ImageDraw.Draw(overlay)
    bb = probe.textbbox((0, 0), label, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]

    pad_h = max(18, round(fsize * 0.65))
    pad_v = max(12, round(fsize * 0.42))
    accent_w = max(6, round(fsize * 0.20))

    cw = tw + pad_h * 2 + accent_w + 10
    ch = th + pad_v * 2

    x1 = int(w * 0.065) - int((1.0 - enter) * 48)
    bottom_ratio = (0.74 if is_vertical else 0.79) if reserve_subtitle_space else (0.86 if is_vertical else 0.90)
    y2 = int(h * bottom_ratio)
    y1 = y2 - ch
    x2 = x1 + cw

    _draw_rounded_card(overlay, (x1, y1, x2, y2), radius=max(12, round(ch * 0.24)), fill_rgb=card_rgb, theme=theme, alpha=vis)
    d = ImageDraw.Draw(overlay)
    d.rounded_rectangle(
        (x1 + 12, y1 + int(ch * 0.22), x1 + 12 + accent_w, y2 - int(ch * 0.22)),
        radius=accent_w // 2,
        fill=accent + (int(255 * vis),),
    )
    d.text((x1 + 12 + accent_w + 14, y1 + pad_v - bb[1]), label, font=font, fill=ink + (int(255 * vis),))
    return overlay


def _format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    mins = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    ms = rem % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def build_subtitle_chunks(transcript: dict, is_vertical: bool = False) -> list[dict]:
    """
    Group Whisper word-level timestamps into crisp, readable subtitle cues
    (4-5 words for 9:16 vertical Shorts, 6-8 words for 16:9 widescreen).
    """
    max_words = 5 if is_vertical else 7
    words: list[dict] = []
    for seg in transcript.get("segments") or []:
        if seg.get("words"):
            for w in seg["words"]:
                wt = (w.get("word") or "").strip()
                if wt:
                    words.append({"word": wt, "start": float(w["start"]), "end": float(w["end"])})
        else:
            txt = (seg.get("text") or "").strip()
            if not txt:
                continue
            toks = txt.split()
            st, en = float(seg["start"]), float(seg["end"])
            step = max(0.05, (en - st) / max(1, len(toks)))
            for i, tk in enumerate(toks):
                words.append({"word": tk, "start": st + i * step, "end": st + (i + 1) * step})

    if not words:
        return []

    chunks: list[dict] = []
    buf: list[dict] = []
    for idx, w in enumerate(words):
        buf.append(w)
        wt = w["word"]
        gap_next = (words[idx + 1]["start"] - w["end"]) if idx + 1 < len(words) else 9.0
        ends_sent = any(wt.endswith(p) for p in (".", "?", "!"))
        ends_comma = wt.endswith(",") and len(buf) >= max(3, max_words - 2)
        if ends_sent or ends_comma or gap_next >= 0.45 or len(buf) >= max_words:
            chunks.append({
                "start": buf[0]["start"],
                "end": buf[-1]["end"],
                "text": " ".join(x["word"] for x in buf).strip(),
                "words": list(buf),
            })
            buf = []
    if buf:
        chunks.append({
            "start": buf[0]["start"],
            "end": buf[-1]["end"],
            "text": " ".join(x["word"] for x in buf).strip(),
            "words": list(buf),
        })
    return chunks


def write_srt_file(transcript: dict, srt_path: Path, is_vertical: bool = False) -> bool:
    chunks = build_subtitle_chunks(transcript, is_vertical=is_vertical)
    if not chunks:
        return False
    lines: list[str] = []
    for idx, c in enumerate(chunks, start=1):
        lines.append(str(idx))
        lines.append(f"{_format_srt_time(c['start'])} --> {_format_srt_time(max(c['start'] + 0.2, c['end']))}")
        lines.append(c["text"])
        lines.append("")
    srt_path.write_text("\n".join(lines), encoding="utf-8")
    return True


def render_subtitle_overlay(
    w: int,
    h: int,
    theme_id: str,
    chunk: dict,
    t_sec: float,
    on_light_bg: bool = False,
) -> Image.Image:
    """
    Render a crisp floating subtitle pill with active-word accent highlight.
    Auto-adapts contrast for both dark talking-head footage and light-theme graphic cards.
    """
    theme = get_theme(theme_id)
    accent = hex_rgb(theme["accent"])
    is_vertical = h > w

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    words = chunk.get("words") or []
    if not words:
        return overlay

    fsize = max(24, round(min(w, h) * (0.042 if is_vertical else 0.036)))
    font = _load_font(fsize, bold=True)
    probe = ImageDraw.Draw(overlay)

    # Measure single line vs soft 2-line wrap
    max_line_w = int(w * (0.84 if is_vertical else 0.72))
    space_w = probe.textbbox((0, 0), " ", font=font)[2]
    lines: list[list[dict]] = []
    cur_line: list[dict] = []
    cur_w = 0
    for wd in words:
        ww = probe.textbbox((0, 0), wd["word"], font=font)[2]
        add_w = ww if not cur_line else space_w + ww
        if cur_line and cur_w + add_w > max_line_w:
            lines.append(cur_line)
            cur_line = [wd]
            cur_w = ww
        else:
            cur_line.append(wd)
            cur_w += add_w
    if cur_line:
        lines.append(cur_line)
    lines = lines[:2]

    line_h = int(fsize * 1.28)
    line_widths = [
        sum(probe.textbbox((0, 0), wd["word"], font=font)[2] for wd in ln) + space_w * max(0, len(ln) - 1)
        for ln in lines
    ]
    block_w = max(line_widths) if line_widths else 0
    block_h = line_h * len(lines)

    pad_x = max(22, round(fsize * 0.75))
    pad_y = max(12, round(fsize * 0.36))
    pill_w = block_w + pad_x * 2
    pill_h = block_h + pad_y * 2

    # Keep clear of circular PiP on bottom-left/right when light graphic is active
    cx = int(w * (0.50 if is_vertical else (0.42 if on_light_bg else 0.50)))
    y_bottom = int(h * (0.84 if is_vertical else 0.935))
    x1 = max(20, min(w - pill_w - 20, cx - pill_w // 2))
    y1 = y_bottom - pill_h
    x2 = x1 + pill_w
    y2 = y_bottom

    d = ImageDraw.Draw(overlay)
    if on_light_bg:
        pill_fill = (17, 21, 28, 228)
    else:
        pill_fill = (14, 17, 23, 208)

    d.rounded_rectangle((x1, y1, x2, y2), radius=max(14, round(pill_h * 0.28)), fill=pill_fill)

    # Render each word with active-word highlight in theme accent color
    for li, ln in enumerate(lines):
        lw = line_widths[li]
        tx = x1 + (pill_w - lw) // 2
        ty = y1 + pad_y + li * line_h
        for wd in ln:
            wt = wd["word"]
            w_w = d.textbbox((0, 0), wt, font=font)[2]
            is_active = wd["start"] - 0.04 <= t_sec <= wd["end"] + 0.08
            color = accent + (255,) if is_active else (255, 255, 255, 255)
            d.text((tx, ty), wt, font=font, fill=color)
            tx += w_w + space_w

    return overlay


def create_circular_mask(size: int) -> np.ndarray:
    """Anti-aliased circular alpha mask float32 array in [0, 1]."""
    scale = 2
    hi = Image.new("L", (size * scale, size * scale), 0)
    d = ImageDraw.Draw(hi)
    d.ellipse((2, 2, size * scale - 3, size * scale - 3), fill=255)
    lo = hi.resize((size, size), resample=Image.Resampling.LANCZOS)
    return np.asarray(lo, dtype=np.float32) / 255.0


def create_circle_ring(size: int, border_px: int, border_rgb: tuple[int, int, int]) -> Image.Image:
    """Pre-rendered clean white border + soft drop shadow ring around circular PiP."""
    pad = max(24, border_px * 5)
    total = size + pad * 2
    canvas = Image.new("RGBA", (total, total), (0, 0, 0, 0))

    shadow = Image.new("RGBA", (total, total), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse((pad, pad + 10, pad + size, pad + size + 10), fill=(17, 21, 28, 75))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))
    canvas.alpha_composite(shadow)

    d = ImageDraw.Draw(canvas)
    d.ellipse(
        (pad - border_px, pad - border_px, pad + size + border_px, pad + size + border_px),
        outline=border_rgb + (255,),
        width=border_px,
    )
    return canvas


def resolve_styles_dir() -> Path | None:
    """Locate 'Styles folder used in the video' locally or via STYLES_DIR env var."""
    env_dir = os.environ.get("STYLES_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        if p.is_dir():
            return p
    local_candidate = Path(__file__).resolve().parent.parent / "Styles folder used in the video"
    if local_candidate.is_dir():
        return local_candidate
    return None


def find_sfx(styles_dir: Path | None, category_prefix: str, filename_hint: str = "") -> Path | None:
    if not styles_dir:
        return None
    sfx_dir = styles_dir / "sound_effects"
    if not sfx_dir.is_dir():
        return None
    matches = sorted(p for p in sfx_dir.glob(f"{category_prefix}*.wav") if not p.name.startswith("._"))
    if not matches:
        return None
    if filename_hint:
        for m in matches:
            if filename_hint in m.name:
                return m
    return matches[0]


def list_broll_categories() -> list[dict]:
    return [
        {"id": "auto", "label": "Auto Match"},
        {"id": "coding", "label": "Coding & Dev"},
        {"id": "datacenter", "label": "AI & Servers"},
        {"id": "hardware", "label": "Chips & Hardware"},
        {"id": "finance", "label": "Markets & Growth"},
        {"id": "none", "label": "Graphics Only"},
    ]


def pick_broll_clip(styles_dir: Path | None, category: str = "auto") -> Path | None:
    if not styles_dir or category == "none":
        return None
    broll_dir = styles_dir / "B rolls"
    if not broll_dir.is_dir():
        return None
    clips = sorted(p for p in broll_dir.glob("*.mp4") if not p.name.startswith("._"))
    if not clips:
        return None

    keywords: dict[str, list[str]] = {
        "coding": ["software_developer", "code_typing", "hands_typing", "scrolling_programming"],
        "datacenter": ["datacenter_server", "humanoid_ai_robot", "glowing_fiber_optic", "server_rack"],
        "hardware": ["cpu_microchip", "pc_motherboard", "high_voltage"],
        "finance": ["stock_market", "us_hundred_dollar"],
        "auto": ["software_developer", "datacenter_server", "cpu_microchip", "glowing_fiber_optic"],
    }
    hints = keywords.get(category, keywords["auto"])
    for h in hints:
        for c in clips:
            if h in c.name.lower():
                return c
    return clips[0]


def load_recipe_meta(styles_dir: Path | None) -> dict:
    if not styles_dir:
        return {}
    recipe_path = styles_dir / "_design_recipes.json"
    if not recipe_path.is_file():
        return {}
    try:
        return json.loads(recipe_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
