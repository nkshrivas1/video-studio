"""API smoke tests covering health/readiness, renderers, cache, compositions CRUD, preview, and /editor."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@test.local")
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass123")
    import importlib
    import app as app_module

    importlib.reload(app_module)
    with TestClient(app_module.app) as tc:
        yield tc


def test_health_readiness_and_authenticated_editor_flow(client: TestClient):
    h = client.get("/api/health")
    assert h.status_code == 200
    assert "cache" in h.json()
    assert "renderers" in h.json()

    r = client.get("/api/health/ready")
    assert r.status_code in (200, 503)

    # /editor is temporarily removed and redirects cleanly to /
    editor_redir = client.get("/editor", follow_redirects=False)
    assert editor_redir.status_code == 302
    assert editor_redir.headers.get("location") == "/"

    # Sign in as seeded admin
    login = client.post("/api/auth/login", data={"email": "admin@test.local", "password": "testpass123"})
    assert login.status_code == 200

    assert client.get("/api/renderers").status_code == 200
    assert client.get("/api/workers").status_code == 200
    assert client.get("/api/cache/stats").status_code == 200

    # Create composition with 0 AI calls
    create = client.post(
        "/api/compositions",
        json={
            "document": {
                "title": "Smoke Composition",
                "width": 640,
                "height": 360,
                "fps": 15,
                "scenes": [
                    {"id": "s1", "track_id": "trk_graphics", "type": "product_reveal", "start": 0.0, "end": 1.2, "headline": "Smoke Test"}
                ],
            }
        },
    )
    assert create.status_code == 200
    comp_id = create.json()["composition"]["id"]

    # Update composition (autosave endpoint)
    doc = create.json()["composition"]["document"]
    doc["title"] = "Smoke Composition Updated"
    upd = client.put(f"/api/compositions/{comp_id}", json={"document": doc})
    assert upd.status_code == 200
    assert upd.json()["composition"]["title"] == "Smoke Composition Updated"

    # Thumbnail renders cleanly
    thumb = client.get(f"/api/compositions/{comp_id}/scenes/s1/thumbnail")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/png"

    # Preview render (cold -> warm cache hit)
    if shutil.which("ffmpeg"):
        p1 = client.post(f"/api/compositions/{comp_id}/preview")
        assert p1.status_code == 200
        assert p1.json()["cache_misses"] == 1
        p2 = client.post(f"/api/compositions/{comp_id}/preview")
        assert p2.status_code == 200
        assert p2.json()["cache_hits"] == 1
        dl = client.get(f"/api/compositions/{comp_id}/render/preview")
        assert dl.status_code == 200

    # Delete composition & verify removal
    assert client.delete(f"/api/compositions/{comp_id}").status_code == 200
    assert client.get(f"/api/compositions/{comp_id}").status_code == 404
