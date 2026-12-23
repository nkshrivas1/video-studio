"""Tests for hardened auth, HMAC OTPs, hashed sessions, atomic job claims, leases, and S3 restart recovery."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from auth import AuthManager, hash_session_token, redact_secret
from jobs import JobManager
from processor import ProcessOptions


def _make_manager(tmp_path: Path, **kwargs) -> JobManager:
    os.environ["DB_BACKEND"] = "sqlite"
    os.environ["POSTGRES_URL"] = ""
    os.environ["S3_BUCKET"] = ""
    return JobManager(tmp_path / "data", **kwargs)


def test_hashed_sessions_and_hmac_otp_and_rate_limit(tmp_path: Path):
    jm = _make_manager(tmp_path)
    user = jm.auth.create_user("alice@example.com", "StrongPass123", name="Alice", email_verified=False)
    assert user["email_verified"] is False

    code, _ = jm.auth.issue_otp("alice@example.com", purpose="verify", cooldown_sec=0)
    assert len(code) == 6

    # Wrong OTP decrements remaining attempts
    with pytest.raises(ValueError, match="Incorrect code"):
        jm.auth.verify_otp("alice@example.com", "000000" if code != "000000" else "111111", purpose="verify")

    # Right OTP verifies user
    verified = jm.auth.verify_otp("alice@example.com", code, purpose="verify")
    assert verified["email_verified"] is True

    # Session token stored ONLY as SHA-256 hash
    raw_token = jm.auth.create_session(user["id"])
    with jm._lock:
        rows = jm._conn.execute("SELECT token_hash FROM sessions").fetchall()
    hashes = {r["token_hash"] for r in rows}
    assert raw_token not in hashes
    assert hash_session_token(raw_token) in hashes
    assert jm.auth.get_user_from_session(raw_token)["email"] == "alice@example.com"

    # Password reset revokes all active sessions
    jm.auth.update_password(user["id"], "NewStrongPass999")
    assert jm.auth.get_user_from_session(raw_token) is None

    # Persistent rate limit blocks after threshold
    bucket = "login:1.2.3.4:alice@example.com"
    for _ in range(3):
        jm.auth.record_rate_hit(bucket)
    allowed, wait_sec = jm.auth.check_rate_limit(bucket, max_hits=3, window_sec=60)
    assert allowed is False
    assert wait_sec >= 1
    jm.auth.clear_rate_limit(bucket)
    assert jm.auth.check_rate_limit(bucket, max_hits=3, window_sec=60)[0] is True

    assert "[REDACTED]" in redact_secret("Failed key AIzaSySecret12345", "AIzaSySecret12345")
    jm.pg.close()


def test_atomic_claim_prevents_duplicate_execution_and_reaps_stale_leases(tmp_path: Path):
    jm = _make_manager(tmp_path, lease_ttl_sec=10.0, max_retries=2, auto_retry=True)
    admin = jm.auth.get_first_admin()
    dummy = tmp_path / "sample.mp4"
    dummy.write_bytes(b"fake")

    job = jm.create_job("sample.mp4", dummy, ProcessOptions(mode="convert_full"), user=admin)
    jid = job["id"]

    # First claim succeeds; second competing worker gets None
    claim1 = jm.claim_job(jid, "worker-A")
    claim2 = jm.claim_job(jid, "worker-B")
    assert claim1 is not None and claim1["worker_id"] == "worker-A"
    assert claim1["attempt_count"] == 1
    assert claim2 is None

    # Simulate dead worker whose lease expired
    with jm._lock:
        jm._conn.execute("UPDATE jobs SET lease_expires_at = ? WHERE id = ?", (time.time() - 5.0, jid))
        jm._conn.commit()
    recovered = jm.reap_stale_jobs()
    assert recovered == 1
    after = jm.get_job(jid)
    assert after["status"] == "queued"
    assert after["worker_id"] == ""

    # Exhaust retries -> lease expiry transitions to failed
    with jm._lock:
        jm._conn.execute(
            "UPDATE jobs SET status='processing', attempt_count=3, max_retries=2, lease_expires_at=? WHERE id=?",
            (time.time() - 5.0, jid),
        )
        jm._conn.commit()
    assert jm.reap_stale_jobs() == 1
    failed = jm.get_job(jid)
    assert failed["status"] == "failed"
    assert failed["error_code"] == "worker_timeout"


def test_s3_queued_jobs_survive_restart(tmp_path: Path):
    data_dir = tmp_path / "data"
    jm1 = JobManager(data_dir)
    admin = jm1.auth.get_first_admin()
    job_s3 = jm1.create_job(
        "big.mp4",
        data_dir / "uploads" / "big.mp4",
        ProcessOptions(mode="auto_edit"),
        user=admin,
        s3_input_key="video-studio/uploads/u1/big.mp4",
    )
    job_local = jm1.create_job(
        "local.mp4",
        data_dir / "uploads" / "local.mp4",
        ProcessOptions(mode="auto_edit"),
        user=admin,
    )
    jm1._conn.close()

    # Restart JobManager — S3 queued job MUST stay queued; local queued job marked failed
    jm2 = JobManager(data_dir)
    assert jm2.get_job(job_s3["id"])["status"] == "queued"
    assert jm2.get_job(job_local["id"])["status"] == "failed"


def test_cooperative_cancel_for_queued_and_processing(tmp_path: Path):
    jm = _make_manager(tmp_path)
    admin = jm.auth.get_first_admin()
    f1 = tmp_path / "a.mp4"
    f1.write_bytes(b"123")
    j1 = jm.create_job("a.mp4", f1, ProcessOptions(), user=admin)
    assert jm.cancel_job(j1["id"]) is True
    assert jm.get_job(j1["id"])["status"] == "cancelled"

    f2 = tmp_path / "b.mp4"
    f2.write_bytes(b"456")
    j2 = jm.create_job("b.mp4", f2, ProcessOptions(), user=admin)
    assert jm.claim_job(j2["id"], "worker-X") is not None
    ev = threading.Event()
    jm._cancel_events[j2["id"]] = ev
    assert jm.cancel_job(j2["id"]) is True
    assert ev.is_set() is True
    assert jm.get_job(j2["id"])["cancel_requested"] is True


def test_queue_and_job_timeouts_prevent_runaway_jobs(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import jobs as jobs_module

    jm = _make_manager(tmp_path, job_timeout_sec=10.0, queue_timeout_sec=60.0)
    admin = jm.auth.get_first_admin()

    # 1. Queue wait timeout expires stale queued jobs and deletes staged upload
    stale_src = jm.uploads_dir / "stale.mp4"
    stale_src.write_bytes(b"stale")
    jq = jm.create_job("stale.mp4", stale_src, ProcessOptions(), user=admin)
    old_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    with jm._lock:
        jm._conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (old_iso, jq["id"]))
        jm._conn.commit()
    assert jm.reap_stale_jobs() >= 1
    expired = jm.get_job(jq["id"])
    assert expired["status"] == "failed"
    assert expired["error_code"] == "queue_timeout"
    assert not stale_src.exists()

    # 2. Active execution timeout fires cancel_event and marks job_timeout (no retry loop!)
    jm.job_timeout_sec = 0.2
    run_src = jm.uploads_dir / "hang.mp4"
    run_src.write_bytes(b"hang")

    def _hanging_job(**kwargs):
        ev = kwargs["cancel_event"]
        ev.wait(timeout=3.0)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(jobs_module, "process_video_job", _hanging_job)
    jh = jm.create_job("hang.mp4", run_src, ProcessOptions(), user=admin, max_retries=3)
    jm.start()
    try:
        deadline = time.time() + 4.0
        while time.time() < deadline:
            cur = jm.get_job(jh["id"])
            if cur["status"] in ("failed", "cancelled", "completed"):
                break
            time.sleep(0.05)
    finally:
        jm.stop()

    after = jm.get_job(jh["id"])
    assert after["status"] == "failed"
    assert after["error_code"] == "job_timeout"
    assert after["can_retry"] is True
    assert run_src.exists()

    # Manual retry resets progress to 0 and re-queues cleanly (never auto-retries)
    retried = jm.retry_job(jh["id"], user_id=admin["id"])
    assert retried["status"] == "queued"
    assert retried["progress"] == 0
    assert retried["error_code"] == ""

