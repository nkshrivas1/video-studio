"""
Optional HyperFrames rendering backend adapter for Video Studio (verified against CLI v0.10.63).

Security & portability guarantees:
- Strictly OPTIONAL: detected via HYPERFRAMES_BIN env var or PATH (requires Node >= 22.19 + FFmpeg).
- License: Apache-2.0 (external CLI invoked out-of-process, never bundled).
- Never executes arbitrary AI-generated code — builds deterministic HTML/CSS/SVG
  strictly from validated SceneItem + ThemeConfig Pydantic JSON (all strings HTML-escaped).
- Gracefully falls back to PillowRenderer when HyperFrames is not installed on the host.
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from PIL import Image

from renderers.base import RendererBackend, RenderResult
from renderers.pillow_renderer import PillowRenderer
from scene_schema import SceneItem, ThemeConfig


def _find_hyperframes_bin() -> str | None:
    env_bin = os.environ.get("HYPERFRAMES_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    return shutil.which("hyperframes")


def build_hyperframes_html(scene: SceneItem, theme: ThemeConfig, *, width: int, height: int, fps: float = 30.0) -> str:
    """
    Generate a safe, self-contained HTML/CSS/SVG composition matching HyperFrames v0.10.63
    root data-* attributes (data-composition-id, data-width, data-height, data-fps, data-duration).
    All text fields are strictly HTML-escaped; zero arbitrary JS/HTML injection.
    """
    bg = html.escape(scene.style.bg_color or theme.bg_color)
    card = html.escape(theme.card_color)
    ink = html.escape(scene.style.color or theme.ink_color)
    muted = html.escape(theme.muted_color)
    accent = html.escape(scene.style.accent_color or theme.accent_color)
    headline = html.escape(scene.headline or scene.label or "Scene")
    subtext = html.escape(scene.subtext or "")
    metric = html.escape(scene.metric_text or "")
    comp_id = html.escape(scene.id or "vs_scene")
    dur = max(0.5, float(scene.duration))
    scale = max(0.25, min(2.5, float(scene.transform.scale)))
    opacity = max(0.0, min(1.0, float(scene.transform.opacity)))
    pos_x = max(0.0, min(1.0, float(scene.transform.x))) * 100.0
    pos_y = max(0.0, min(1.0, float(scene.transform.y))) * 100.0

    # Minimal vector SVG ring/accent badge (tests real SVG rendering in HyperFrames)
    svg_accent = (
        f'<svg class="hf-svg" width="56" height="56" viewBox="0 0 56 56" aria-hidden="true">'
        f'<circle cx="28" cy="28" r="24" fill="none" stroke="{accent}" stroke-opacity="0.22" stroke-width="4"/>'
        f'<circle cx="28" cy="28" r="24" fill="none" stroke="{accent}" stroke-width="4" '
        f'stroke-dasharray="151" stroke-dashoffset="42" stroke-linecap="round"/></svg>'
    )

    body_inner = (
        f'<div class="hf-hero">{svg_accent}<h1 class="hf-title">{headline}</h1>'
        f'<div class="hf-rule"></div>'
        f'{f"<p class=hf-sub>{subtext}</p>" if subtext else ""}</div>'
    )
    if scene.type == "metric_pulse":
        pct = int(round(max(0.05, min(1.0, scene.progress_val)) * 100))
        body_inner = (
            f'<div class="hf-card">'
            f'<div class="hf-row">{svg_accent}<div class="hf-metric">{metric or f"{pct}%"}</div></div>'
            f'<div class="hf-sub">{headline}</div>'
            f'<div class="hf-track"><div class="hf-fill" style="--target:{pct}%"></div></div>'
            f'</div>'
        )
    elif scene.type == "checklist_card" and scene.items:
        rows = "".join(
            f'<li style="animation-delay:{0.10 + i * 0.14:.2f}s"><span>{i+1}</span>{html.escape(it)}</li>'
            for i, it in enumerate(scene.items[:5])
        )
        body_inner = f'<div class="hf-card"><h2 class="hf-title-sm">{headline}</h2><ul class="hf-list">{rows}</ul></div>'
    elif scene.type == "infographic_bar" and scene.bars:
        max_v = max((float(b.value) for b in scene.bars), default=1.0) or 1.0
        rows = "".join(
            f'<div class="hf-bar-row"><div class="hf-bar-meta"><span>{html.escape(b.label)}</span>'
            f'<span>{b.value:g}</span></div><div class="hf-track">'
            f'<div class="hf-fill" style="--target:{(float(b.value)/max_v)*100:.1f}%;'
            f'background:{html.escape(b.color or accent)};"></div></div></div>'
            for b in scene.bars[:6]
        )
        body_inner = f'<div class="hf-card"><h2 class="hf-title-sm">{headline}</h2>{rows}</div>'
    elif scene.type in {"callout_card", "product_reveal"}:
        sub_html = f'<p class="hf-sub">{subtext}</p>' if subtext else ""
        body_inner = f'<div class="hf-card hf-accent-left"><div class="hf-row">{svg_accent}<h2 class="hf-title-sm" style="margin:0;">{headline}</h2></div>{sub_html}</div>'
    elif scene.type == "lower_third":
        body_inner = f'<div class="hf-lower-third">{headline}</div>'
    elif scene.type == "cinematic_caption":
        body_inner = f'<div class="hf-hero" style="text-align:center;"><h1 class="hf-title">{headline}</h1><div class="hf-rule" style="margin:24px auto 0;"></div></div>'

    grid_css = ""
    if theme.grid_style in {"grid", "blueprint"}:
        grid_css = (
            "background-image: linear-gradient(to right, rgba(17,21,28,0.06) 1px, transparent 1px), "
            "linear-gradient(to bottom, rgba(17,21,28,0.06) 1px, transparent 1px); background-size: 72px 72px;"
        )
    elif theme.grid_style == "dots":
        grid_css = "background-image: radial-gradient(rgba(17,21,28,0.16) 1.5px, transparent 1.5px); background-size: 36px 36px;"

    fade_out_delay = max(0.2, dur - 0.28)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width={width}, height={height}" />
<title>{headline}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {width}px; height: {height}px; overflow: hidden;
    background: {bg}; color: {ink};
    font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", "Inter", sans-serif;
    {grid_css}
  }}
  #root {{
    position: relative; width: {width}px; height: {height}px;
    opacity: {opacity};
  }}
  .hf-stage {{
    position: absolute; left: {pos_x:.2f}%; top: {pos_y:.2f}%;
    transform: translate(-50%, -50%) scale({scale});
    width: 86%; display: flex; align-items: center; justify-content: center;
    animation: hfExit 0.26s ease-in {fade_out_delay:.2f}s forwards;
  }}
  .hf-hero {{ max-width: 90%; animation: hfEnter 0.45s cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
  .hf-row {{ display: flex; align-items: center; gap: 22px; }}
  .hf-svg {{ flex-shrink: 0; animation: hfSpin 1.1s cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
  .hf-card {{
    background: {card}; border-radius: 26px; padding: 52px 60px; min-width: 68%;
    box-shadow: 0 28px 60px rgba(17, 21, 28, 0.12);
    animation: hfEnter 0.48s cubic-bezier(0.16, 1, 0.3, 1) forwards;
  }}
  .hf-accent-left {{ border-left: 10px solid {accent}; }}
  .hf-title {{ font-size: clamp(42px, 6.2vw, 108px); font-weight: 800; letter-spacing: -0.04em; line-height: 1.05; }}
  .hf-title-sm {{ font-size: clamp(30px, 4.0vw, 66px); font-weight: 800; letter-spacing: -0.03em; margin-bottom: 16px; }}
  .hf-rule {{ height: 7px; width: 180px; border-radius: 99px; background: {accent}; margin-top: 22px; animation: hfGrow 0.6s cubic-bezier(0.16, 1, 0.3, 1) forwards; transform-origin: left; }}
  .hf-metric {{ font-size: clamp(54px, 7.6vw, 124px); font-weight: 800; color: {accent}; letter-spacing: -0.04em; line-height: 1; }}
  .hf-sub {{ font-size: clamp(20px, 2.2vw, 34px); color: {muted}; margin-top: 12px; }}
  .hf-track {{ width: 100%; height: 16px; border-radius: 99px; background: rgba(17,21,28,0.08); margin-top: 22px; overflow: hidden; }}
  .hf-fill {{ height: 100%; width: var(--target, 75%); background: {accent}; border-radius: 99px; animation: hfBar 0.72s cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
  .hf-list {{ list-style: none; display: grid; gap: 16px; margin-top: 14px; }}
  .hf-list li {{ display: flex; align-items: center; gap: 16px; font-size: clamp(22px, 2.4vw, 38px); font-weight: 700; opacity: 0; animation: hfEnter 0.38s cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
  .hf-list li span {{ width: 42px; height: 42px; border-radius: 99px; background: {accent}; color: #fff; display: grid; place-items: center; font-size: 20px; }}
  .hf-bar-row {{ margin-top: 16px; }}
  .hf-bar-meta {{ display: flex; justify-content: space-between; font-size: 22px; font-weight: 700; }}
  .hf-lower-third {{ background: {card}; border-left: 8px solid {accent}; padding: 20px 30px; border-radius: 14px; font-size: 32px; font-weight: 800; box-shadow: 0 18px 40px rgba(17,21,28,0.14); animation: hfEnter 0.36s cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
  @keyframes hfEnter {{ from {{ opacity: 0; transform: translateY(24px); }} to {{ opacity: 1; transform: translateY(0); }} }}
  @keyframes hfExit {{ from {{ opacity: 1; }} to {{ opacity: 0.92; }} }}
  @keyframes hfGrow {{ from {{ transform: scaleX(0); }} to {{ transform: scaleX(1); }} }}
  @keyframes hfBar {{ from {{ width: 0%; }} to {{ width: var(--target, 75%); }} }}
  @keyframes hfSpin {{ from {{ transform: rotate(-70deg); opacity: 0; }} to {{ transform: rotate(0deg); opacity: 1; }} }}
</style>
</head>
<body>
  <div id="root" data-composition-id="{comp_id}" data-width="{width}" data-height="{height}" data-fps="{int(round(fps))}" data-start="0" data-duration="{dur:.2f}">
    <main class="hf-stage">{body_inner}</main>
  </div>
</body>
</html>
"""


class HyperFramesRenderer(RendererBackend):
    name = "hyperframes"
    display_name = "HyperFrames (Optional HTML/SVG Engine)"
    description = "Declarative HTML/CSS/SVG motion graphics rendered via external HyperFrames CLI (Apache-2.0) when installed."

    def __init__(self) -> None:
        self._fallback = PillowRenderer()

    def binary_path(self) -> str | None:
        return _find_hyperframes_bin()

    def is_available(self) -> bool:
        return self.binary_path() is not None

    def capabilities(self) -> dict[str, Any]:
        caps = super().capabilities()
        caps["binary_detected"] = self.binary_path()
        caps["fallback_backend"] = "pillow"
        caps["license"] = "Apache-2.0"
        caps["note"] = (
            "Ready to render HTML/CSS/SVG scenes via HyperFrames CLI."
            if self.is_available()
            else "HyperFrames CLI not installed on this host (requires Node >= 22.19; set HYPERFRAMES_BIN); falls back cleanly to Pillow."
        )
        return caps

    def render_scene_frame(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        width: int,
        height: int,
        t_norm: float,
    ) -> Image.Image:
        return self._fallback.render_scene_frame(scene, theme, width=width, height=height, t_norm=t_norm)

    def render_scene_clip(
        self,
        scene: SceneItem,
        theme: ThemeConfig,
        *,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        preset: str = "veryfast",
        crf: str = "22",
        cancel_event: threading.Event | None = None,
    ) -> RenderResult:
        bin_path = self.binary_path()
        if not bin_path:
            res = self._fallback.render_scene_clip(
                scene, theme, output_path=output_path,
                width=width, height=height, fps=fps,
                preset=preset, crf=crf, cancel_event=cancel_event,
            )
            res.extra["requested_backend"] = self.name
            res.extra["fallback_reason"] = "hyperframes_not_installed"
            return res

        output_path.parent.mkdir(parents=True, exist_ok=True)
        html_doc = build_hyperframes_html(scene, theme, width=width, height=height, fps=fps)
        quality_flag = "draft" if preset == "ultrafast" else "standard"
        with tempfile.TemporaryDirectory(prefix="vs_hf_") as tmp_dir:
            html_path = Path(tmp_dir) / "index.html"
            html_path.write_text(html_doc, encoding="utf-8")
            cmd = [
                bin_path, "render", str(tmp_dir),
                "-o", str(output_path),
                "-f", str(int(round(fps))),
                "-q", quality_flag,
                "--no-browser-gpu",
            ]
            env = os.environ.copy()
            # Allow HYPERFRAMES_NODE_BIN_DIR to prepend Node 22+ cleanly without touching global PATH
            extra_node = os.environ.get("HYPERFRAMES_NODE_BIN_DIR", "").strip()
            if extra_node:
                env["PATH"] = f"{extra_node}:{env.get('PATH', '')}"
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            try:
                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        proc.kill()
                        proc.wait(timeout=3)
                        raise RuntimeError("Render cancelled by user")
                    threading.Event().wait(0.1)
                if proc.returncode != 0 or not output_path.is_file():
                    err = (proc.stderr.read() if proc.stderr else "").strip()[-600:]
                    out = (proc.stdout.read() if proc.stdout else "").strip()[-400:]
                    raise RuntimeError(f"HyperFrames CLI failed (rc={proc.returncode}): {err or out}")
            finally:
                if proc.poll() is None:
                    proc.kill()

        return RenderResult(
            output_path=output_path,
            renderer_used=self.name,
            cache_hit=False,
            duration_sec=scene.duration,
            width=width,
            height=height,
        )
