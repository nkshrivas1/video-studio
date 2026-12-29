"""Tests for real Adobe Premiere Pro (FCP7 XML), CapCut draft ZIP, and VN export ZIP."""

from __future__ import annotations

import importlib
import io
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from timeline_exporter import (
    build_capcut_draft_zip,
    build_fcpxml_v19,
    build_premiere_fcp7_xml,
    build_vn_export_zip,
    extract_job_timeline,
)

SAMPLE_SRT = """1
00:00:00,500 --> 00:00:03,000
Welcome to Video Studio.

2
00:00:03,200 --> 00:00:06,400
Export cleanly to Premiere, CapCut, or VN.
"""


def _sample_job() -> dict:
    return {
        "id": "job_exp_01",
        "original_name": "Launch Demo Final.mov",
        "status": "completed",
        "result": {
            "source_name": "Launch Demo Final.mov",
            "source_meta": {"duration": 22.0, "width": 1920, "height": 1080, "fps": 29.97, "has_audio": True},
            "outputs": [
                {
                    "index": 1,
                    "filename": "Launch_Demo_Final_16x9_edited.mp4",
                    "duration_sec": 12.5,
                    "width": 1920,
                    "height": 1080,
                }
            ],
            "edit_summary": {
                "edited_duration_sec": 12.5,
                "srt_file": "Launch_Demo_Final.srt",
                "retake_snippets": ["um let me restart that"],
                "beat_table": [
                    {"time": "0.5s – 3.5s", "type": "Title + PiP (AI)", "spoken": "LAUNCH DEMO", "visual": "LAUNCH DEMO"},
                    {"time": "4.0s – 8.0s", "type": "B-Roll + PiP (AI)", "spoken": "FAST WORKFLOW", "visual": "Laptop Edit Cutaway"},
                ],
            },
        },
    }


def test_premiere_fcp7_xml_structure():
    tl = extract_job_timeline(_sample_job(), srt_text=SAMPLE_SRT)
    xml_bytes = build_premiere_fcp7_xml(tl)
    root = ET.fromstring(xml_bytes)
    assert root.tag == "xmeml"
    assert root.attrib["version"] == "4"
    seq = root.find("sequence")
    assert seq is not None
    assert seq.findtext("rate/timebase") == "30"
    assert seq.findtext("rate/ntsc") == "TRUE"
    assert seq.findtext("media/video/format/samplecharacteristics/width") == "1920"
    assert seq.findtext("media/video/format/samplecharacteristics/height") == "1080"
    assert len(seq.findall("media/video/track/clipitem")) == 1
    # Stereo audio tracks (L + R)
    assert len(seq.findall("media/audio/track")) == 2
    # 2 beat_table markers + 2 subtitle markers
    markers = seq.findall("marker")
    assert len(markers) == 4
    assert any("LAUNCH DEMO" in (m.findtext("name") or "") for m in markers)
    assert any("Welcome to Video Studio" in (m.findtext("comment") or "") for m in markers)


def test_fcpxml_v19_structure():
    tl = extract_job_timeline(_sample_job(), srt_text=SAMPLE_SRT)
    root = ET.fromstring(build_fcpxml_v19(tl))
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.9"
    fmt = root.find("resources/format")
    assert fmt is not None and fmt.attrib["width"] == "1920" and fmt.attrib["height"] == "1080"
    spine_clips = root.findall("library/event/project/sequence/spine/asset-clip")
    assert len(spine_clips) == 1
    assert len(spine_clips[0].findall("marker")) == 4


def test_capcut_and_vn_zip_packages():
    tl = extract_job_timeline(_sample_job(), srt_text=SAMPLE_SRT)

    # CapCut draft ZIP
    cc_bytes = build_capcut_draft_zip(tl)
    with zipfile.ZipFile(io.BytesIO(cc_bytes), "r") as zf:
        names = set(zf.namelist())
        content_name = next(n for n in names if n.endswith("draft_content.json"))
        meta_name = next(n for n in names if n.endswith("draft_meta_info.json"))
        assert any(n.endswith("subtitles.srt") for n in names)
        assert any(n.endswith("README_CAPCUT.txt") for n in names)

        draft = json.loads(zf.read(content_name).decode("utf-8"))
        assert draft["canvas_config"]["width"] == 1920
        assert draft["canvas_config"]["ratio"] == "16:9"
        assert draft["duration"] == 12_500_000
        assert len(draft["materials"]["videos"]) == 1
        assert len(draft["materials"]["texts"]) == 4  # 2 subs + 2 beat markers
        assert len(draft["tracks"]) == 3  # video + subtitles + graphic markers

        meta = json.loads(zf.read(meta_name).decode("utf-8"))
        assert meta["draft_id"] == draft["id"]

    # VN export ZIP
    vn_bytes = build_vn_export_zip(tl)
    with zipfile.ZipFile(io.BytesIO(vn_bytes), "r") as zf:
        names = set(zf.namelist())
        fcpxml_name = next(n for n in names if n.endswith("_vn_timeline.fcpxml"))
        fcp7_name = next(n for n in names if n.endswith("_vn_fcp7.xml"))
        assert any(n.endswith(".srt") for n in names)
        assert "markers.csv" in names
        assert "README_VN.txt" in names
        assert ET.fromstring(zf.read(fcpxml_name)).tag == "fcpxml"
        assert ET.fromstring(zf.read(fcp7_name)).tag == "xmeml"
        csv_text = zf.read("markers.csv").decode("utf-8")
        assert "LAUNCH DEMO" in csv_text
        assert "Welcome to Video Studio" in csv_text


def test_export_api_endpoints_and_editor_redirect(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setenv("ADMIN_EMAIL", "exp@test.local")
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass123")

    import app as app_mod
    importlib.reload(app_mod)

    with TestClient(app_mod.app) as client:
        assert client.get("/editor", follow_redirects=False).status_code == 302
        client.post("/api/auth/login", data={"email": "exp@test.local", "password": "testpass123"})

        user_id = client.get("/api/auth/me").json()["user"]["id"]
        out_dir = app_mod.job_manager.outputs_dir / "j_exp_api"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "Launch_Demo_Final.srt").write_text(SAMPLE_SRT, encoding="utf-8")

        job = _sample_job()
        with app_mod.job_manager._lock:
            app_mod.job_manager._conn.execute(
                """INSERT INTO jobs (id, original_name, source_path, output_dir, options_json, status, progress, stage, result_json, ai_credits_used, created_at, updated_at, expires_at, user_id, user_email)
                   VALUES (?, ?, '', ?, '{}', 'completed', 100, 'Done', ?, 0, '2026-12-29T00:00:00+00:00', '2026-12-29T00:00:00+00:00', 9999999999, ?, 'exp@test.local')""",
                ("j_exp_api", job["original_name"], str(out_dir), json.dumps(job["result"]), user_id),
            )
            app_mod.job_manager._conn.commit()

        # Verify Premiere XML
        r_pr = client.get("/api/jobs/j_exp_api/export/premiere")
        assert r_pr.status_code == 200
        assert "application/xml" in r_pr.headers["content-type"]
        assert "_premiere.xml" in r_pr.headers["content-disposition"]
        assert ET.fromstring(r_pr.content).tag == "xmeml"

        # Verify CapCut ZIP
        r_cc = client.get("/api/jobs/j_exp_api/export/capcut")
        assert r_cc.status_code == 200
        assert "application/zip" in r_cc.headers["content-type"]
        assert "_capcut_draft.zip" in r_cc.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r_cc.content), "r") as zf:
            assert any(n.endswith("draft_content.json") for n in zf.namelist())

        # Verify VN ZIP
        r_vn = client.get("/api/jobs/j_exp_api/export/vn")
        assert r_vn.status_code == 200
        assert "application/zip" in r_vn.headers["content-type"]
        assert "_vn_export.zip" in r_vn.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r_vn.content), "r") as zf:
            assert any(n.endswith("_vn_timeline.fcpxml") for n in zf.namelist())

        # Invalid format rejected cleanly
        assert client.get("/api/jobs/j_exp_api/export/invalid").status_code == 400
