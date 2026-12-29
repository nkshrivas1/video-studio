"""End-to-end integration tests for the Clipfields-style Creator Editing Experience."""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from renderers.pillow_renderer import PillowRenderer
from scene_schema import Composition, SceneItem, StyleOverrides, ThemeConfig, TransformConfig


def _make_synthetic_video(path: Path, duration: float = 2.0, width: int = 640, height: int = 360) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=duration={duration}:size={width}x{height}:rate=30",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return path


def _make_png_bytes(width: int = 200, height: int = 120, color=(255, 85, 0, 255)) -> bytes:
    im = Image.new("RGBA", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_shape_and_image_overlay_rendering(tmp_path: Path):
    pr = PillowRenderer()
    theme = ThemeConfig()
    transparent = Image.new("RGBA", (480, 270), (0, 0, 0, 0))

    for shape_kind in ("rect", "pill", "circle", "line", "frame"):
        sc = SceneItem(
            id=f"shp_{shape_kind}",
            track_id="trk_graphics",
            type="shape_overlay",
            start=0.0,
            end=2.0,
            style=StyleOverrides(shape_kind=shape_kind, bg_color="#FF5500", outline_width=4, outline_color="#11151C"),
        )
        out = pr.render_scene_frame(sc, theme, width=480, height=270, t_norm=0.5, base_override=transparent)
        assert out.size == (480, 270)
        assert out.mode == "RGBA"
        # Ensure non-empty pixels were drawn on transparent overlay
        assert out.getbbox() is not None

    img_path = tmp_path / "badge.png"
    img_path.write_bytes(_make_png_bytes(320, 120))
    for fit in ("contain", "cover", "stretch"):
        sc_img = SceneItem(
            id=f"img_{fit}",
            track_id="trk_images",
            type="image_overlay",
            start=0.0,
            end=2.0,
            asset_path=str(img_path),
            transform=TransformConfig(x=0.5, y=0.5, scale=0.8, opacity=0.85),
            style=StyleOverrides(image_fit=fit, border_radius=16),
        )
        out = pr.render_scene_frame(sc_img, theme, width=480, height=270, t_norm=0.5, base_override=transparent)
        assert out.size == (480, 270)
        assert out.getbbox() is not None


def test_default_tracks_and_legacy_subtitle_compat():
    comp = Composition(title="Tracks Check")
    assert len(comp.tracks) == 6
    assert [t.id for t in comp.tracks] == [
        "trk_video", "trk_images", "trk_graphics", "trk_text", "trk_subtitles", "trk_audio"
    ]
    # Legacy subtitle without 'enabled' still defaults to True
    legacy = Composition.model_validate({
        "title": "Legacy",
        "subtitles": [{"id": "s1", "start": 0.0, "end": 1.5, "text": "Hello"}],
    })
    assert legacy.subtitles[0].enabled is True


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg not installed")
def test_clipfields_end_to_end_creator_workflow(tmp_path: Path, monkeypatch):
    import importlib

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setenv("SMTP_HOST", "")
    monkeypatch.setenv("ADMIN_EMAIL", "creator@test.local")
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass123")

    import app as studio_app
    importlib.reload(studio_app)

    with TestClient(studio_app.app) as client:
        login = client.post("/api/auth/login", data={"email": "creator@test.local", "password": "testpass123"})
        assert login.status_code == 200, login.text

        comp_id = None
        try:
            # 1. /editor redirects cleanly to / while built-in editor is disabled
            ed = client.get("/editor", follow_redirects=False)
            assert ed.status_code == 302
            assert ed.headers.get("location") == "/"

            c_res = client.post("/api/compositions", json={
                "document": {
                    "title": "Clipfields E2E Test",
                    "width": 640,
                    "height": 360,
                    "fps": 15,
                    "duration_sec": 2.0,
                    "scenes": [],
                    "subtitles": [],
                }
            })
            assert c_res.status_code == 200, c_res.text
            comp_id = c_res.json()["composition"]["id"]

            # 2. Upload raw talking-head video & verify waveform peaks + streaming
            raw_vid = _make_synthetic_video(tmp_path / "talk.mp4", duration=2.0, width=640, height=360)
            with raw_vid.open("rb") as f:
                up_v = client.post(f"/api/compositions/{comp_id}/media", files={"file": ("talk.mp4", f, "video/mp4")})
            assert up_v.status_code == 200, up_v.text
            v_asset = up_v.json()["asset"]
            assert v_asset["kind"] == "video"
            assert v_asset["width"] == 640 and v_asset["height"] == 360
            assert v_asset["duration_sec"] >= 1.9
            assert len(v_asset["peaks"]) == 120
            stream_res = client.get(v_asset["url"])
            assert stream_res.status_code == 200 and len(stream_res.content) > 1000

            # 3. Upload image overlay
            png_bytes = _make_png_bytes(220, 140)
            up_i = client.post(f"/api/compositions/{comp_id}/media", files={"file": ("photo.png", png_bytes, "image/png")})
            assert up_i.status_code == 200, up_i.text
            i_asset = up_i.json()["asset"]
            assert i_asset["kind"] == "image" and i_asset["width"] == 220

            # 4. Transcribe raw video (mock Whisper return for fast deterministic CI; real API path wired)
            fake_tr = {
                "language": "en",
                "segments": [
                    {"start": 0.0, "end": 1.0, "text": "Welcome to Video Studio.", "words": []},
                    {"start": 1.0, "end": 2.0, "text": "Let us cut this retake.", "words": []},
                ],
            }
            with patch("audio_director.transcribe_audio_local", return_value=fake_tr):
                tr_res = client.post(f"/api/compositions/{comp_id}/transcribe")
            assert tr_res.status_code == 200, tr_res.text
            assert tr_res.json()["cue_count"] == 2
            doc = tr_res.json()["composition"]["document"]

            # 5. Edit transcript text, soft-cut cue #2 (enabled=False), insert image + shape + lower_third
            doc["subtitles"][0]["text"] = "Edited caption text."
            doc["subtitles"][1]["enabled"] = False
            doc["scenes"].extend([
                {
                    "id": "img_1", "track_id": "trk_images", "type": "image_overlay",
                    "label": "photo.png", "start": 0.2, "end": 1.2,
                    "asset_path": i_asset["local_path"], "asset_label": i_asset["id"],
                    "transform": {"x": 0.8, "y": 0.25, "scale": 0.45, "opacity": 0.95},
                    "style": {"image_fit": "cover", "border_radius": 14},
                },
                {
                    "id": "shp_1", "track_id": "trk_graphics", "type": "shape_overlay",
                    "label": "Accent Pill", "start": 0.0, "end": 0.9,
                    "style": {"shape_kind": "pill", "bg_color": "#FF5500"},
                    "transform": {"x": 0.2, "y": 0.2, "scale": 0.5, "opacity": 0.85},
                },
                {
                    "id": "lt_1", "track_id": "trk_text", "type": "lower_third",
                    "label": "Intro", "start": 0.1, "end": 1.6,
                    "headline": "Creator Edit Test",
                },
            ])
            save_res = client.put(f"/api/compositions/{comp_id}", json={"document": doc})
            assert save_res.status_code == 200, save_res.text

            # Reopen and verify persistence
            reopen = client.get(f"/api/compositions/{comp_id}")
            assert reopen.status_code == 200
            rdoc = reopen.json()["composition"]["document"]
            assert rdoc["subtitles"][0]["text"] == "Edited caption text."
            assert rdoc["subtitles"][1]["enabled"] is False
            assert any(s["id"] == "img_1" for s in rdoc["scenes"])

            # 6. Check B-roll listing & optional local AI-assist ($0, zero API key!)
            broll_res = client.get(f"/api/compositions/{comp_id}/broll")
            assert broll_res.status_code == 200
            assert "broll" in broll_res.json()

            ai_res = client.post(
                f"/api/compositions/{comp_id}/ai-suggest",
                json={"action": "captions", "provider": "local", "prompt": "Focus on key lines"},
            )
            assert ai_res.status_code == 200, ai_res.text
            ai_data = ai_res.json()
            assert ai_data["cost_usd"] == 0.0
            assert len(ai_data["suggestions"]) >= 1

            # 7. Preview & Final export compositing over uploaded raw video + cache hit check!
            prev1 = client.post(f"/api/compositions/{comp_id}/preview")
            assert prev1.status_code == 200, prev1.text
            pd1 = prev1.json()
            assert pd1["cache_misses"] == 1 and pd1["size_mb"] >= 0.0
            assert "pillow" in pd1["renderers_used"] and "ffmpeg" in pd1["renderers_used"]

            # Second identical preview hits cache instantly!
            prev2 = client.post(f"/api/compositions/{comp_id}/preview")
            assert prev2.status_code == 200, prev2.text
            assert prev2.json()["cache_hits"] == 1 and prev2.json()["cache_misses"] == 0

            # Final export preserves audio + video sync
            fin = client.post(f"/api/compositions/{comp_id}/export")
            assert fin.status_code == 200, fin.text
            fd = fin.json()
            assert fd["quality_tier"] == "final"
            dl = client.get(f"/api/compositions/{comp_id}/render/final?download=true")
            assert dl.status_code == 200 and len(dl.content) > 2000

            # Verify audio track survived in final MP4 via ffprobe
            fin_file = tmp_path / "exported.mp4"
            fin_file.write_bytes(dl.content)
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "default=noprint_wrappers=1", str(fin_file)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
            )
            assert "codec_type=video" in probe.stdout
            assert "codec_type=audio" in probe.stdout
        finally:
            # 8. Delete cleans up editor_media/{comp_id}
            if comp_id:
                media_dir = studio_app.DATA_DIR / "editor_media" / comp_id
                del_res = client.delete(f"/api/compositions/{comp_id}")
                assert del_res.status_code == 200
                assert not media_dir.exists()
