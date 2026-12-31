"""
Reliable SQLite + PostgreSQL job store, composition store, cache coordinator,
and multi-worker background queue for Video Studio.

Key reliability features:
- Atomic job claiming (prevents duplicate execution across concurrent workers)
- Worker heartbeats + lease expiration + stale-job recovery reaper
- Exponential backoff retries for transient failures (network/S3/LLM timeouts)
- Cooperative cancellation for both queued AND actively processing jobs
- Transactional sync_outbox so temporary PostgreSQL blips never silently lose sync
- PostgreSQL production source-of-truth hydration when DB_BACKEND=postgres
- Built-in Compositions CRUD + content-addressed RenderCacheManager
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_providers.pricing import estimate_cost_usd
from auth import AuthManager
from cache_manager import RenderCacheManager
from pg_store import PostgresStore
from processor import JobCancelledError, ProcessOptions, process_video_job
from s3_store import S3Store


def estimate_token_cost_usd(provider: str, model: str, tokens: int) -> float:
    """Per-model token cost estimate in USD ($0.00 for local & Ollama)."""
    return estimate_cost_usd(provider, model, total_tokens=int(tokens or 0))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_transient_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__}: {exc}".lower()
    # Never retry OOM kills, SIGKILL, FFmpeg timeouts, or invalid inputs — retrying loops the same crash!
    if any(
        k in msg
        for k in (
            "invalid", "unsupported", "no valid video stream", "too short", "cancelled",
            "out of memory", "sigkill", "rc=-9", "ffmpeg timed out", "timeoutexpired",
            "base jump-cut render failed", "chunked cut", "motion graphics encode failed",
            "audio/sfx mix failed", "no space left", "permission denied",
        )
    ):
        return False
    return any(
        k in msg
        for k in (
            "connection reset", "connection refused", "connection aborted",
            "temporary failure", "throttl", "rate limit", "http 5", "http 429",
            "broken pipe", "reset by peer", "endpointconnectionerror",
        )
    )


def _classify_error(exc: Exception) -> str:
    if isinstance(exc, JobCancelledError) or "cancelled" in str(exc).lower():
        return "cancelled"
    msg = str(exc).lower()
    if "ffmpeg" in msg:
        return "ffmpeg_error"
    if "s3" in msg or "botocore" in msg:
        return "storage_error"
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "no valid video stream" in msg or "unsupported" in msg:
        return "invalid_input"
    return "processing_error"


class QueueLimitError(Exception):
    """Raised when global queue or per-user active job limit is reached."""


class JobManager:
    def __init__(
        self,
        data_dir: Path,
        file_retention_minutes: int = 15,
        max_concurrent_jobs: int = 1,
        max_queue_size: int = 20,
        max_active_per_user: int = 2,
        heartbeat_interval_sec: float = 5.0,
        lease_ttl_sec: float = 45.0,
        max_retries: int = 2,
        job_timeout_sec: float | None = None,
        queue_timeout_sec: float | None = None,
        auto_retry: bool | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.uploads_dir = self.data_dir / "uploads"
        self.outputs_dir = self.data_dir / "outputs"
        self.styles_ref_dir = self.data_dir / "style_refs"
        self.cache_dir = self.data_dir / "cache"
        self.db_path = self.data_dir / "jobs.db"
        self.file_retention_minutes = max(1, int(file_retention_minutes))
        self.max_concurrent_jobs = max(1, min(8, int(max_concurrent_jobs)))
        self.max_queue_size = max(1, int(max_queue_size))
        self.max_active_per_user = max(1, int(max_active_per_user))
        self.heartbeat_interval_sec = max(1.0, float(heartbeat_interval_sec))
        self.lease_ttl_sec = max(10.0, float(lease_ttl_sec))
        self.default_max_retries = max(0, min(5, int(max_retries)))
        if auto_retry is None:
            self.auto_retry = os.environ.get("AUTO_RETRY_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
        else:
            self.auto_retry = bool(auto_retry)
        self.job_timeout_sec = max(5.0, float(job_timeout_sec if job_timeout_sec is not None else os.environ.get("JOB_TIMEOUT_SEC", "900")))
        self.queue_timeout_sec = max(5.0, float(queue_timeout_sec if queue_timeout_sec is not None else os.environ.get("QUEUE_TIMEOUT_SEC", "1800")))
        self.instance_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"

        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.styles_ref_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_db()

        self.pg = PostgresStore()
        self.s3 = S3Store()
        self.cache = RenderCacheManager(self.cache_dir, self._conn, self._lock, pg_store=self.pg)
        self.auth = AuthManager(
            self._conn,
            self._lock,
            pg_store=self.pg,
            secret_file=self.data_dir / ".secret_key",
            skip_seed=self.pg.is_source_of_truth,
        )
        if self.pg.is_source_of_truth:
            self._hydrate_from_postgres()
            self.auth.ensure_default_admin()
        self._backfill_job_analytics()
        self._sync_all_to_postgres()

        self._queue: queue.Queue[str | None] = queue.Queue()
        self._ephemeral_ai_keys: dict[str, str] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._worker_state: dict[str, dict[str, Any]] = {}
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._workers = [
            threading.Thread(target=self._worker_loop, args=(f"{self.instance_id}-w{i+1}",), name=f"video-worker-{i+1}", daemon=True)
            for i in range(self.max_concurrent_jobs)
        ]
        self._cleaner = threading.Thread(target=self._maintenance_loop, name="maintenance-worker", daemon=True)

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    original_name TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    output_dir TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'Queued',
                    error TEXT,
                    result_json TEXT,
                    ai_credits_used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            existing_cols = {
                r[1] for r in self._conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            migrations = [
                ("user_id", "TEXT DEFAULT ''"),
                ("user_email", "TEXT DEFAULT ''"),
                ("ai_provider", "TEXT DEFAULT 'local'"),
                ("ai_model", "TEXT DEFAULT ''"),
                ("ai_tokens_used", "INTEGER NOT NULL DEFAULT 0"),
                ("estimated_cost_usd", "REAL NOT NULL DEFAULT 0.0"),
                ("source_duration_sec", "REAL NOT NULL DEFAULT 0.0"),
                ("edited_duration_sec", "REAL NOT NULL DEFAULT 0.0"),
                ("elapsed_sec", "REAL NOT NULL DEFAULT 0.0"),
                ("output_size_mb", "REAL NOT NULL DEFAULT 0.0"),
                ("retakes_removed", "INTEGER NOT NULL DEFAULT 0"),
                ("silence_removed_sec", "REAL NOT NULL DEFAULT 0.0"),
                ("mode", "TEXT DEFAULT 'auto_edit'"),
                ("output_format", "TEXT DEFAULT '16:9'"),
                ("media_purged", "INTEGER NOT NULL DEFAULT 0"),
                ("media_purged_at", "TEXT"),
                ("s3_input_key", "TEXT DEFAULT ''"),
                ("s3_output_keys_json", "TEXT DEFAULT ''"),
                ("storage_backend", "TEXT DEFAULT 'local'"),
                ("worker_id", "TEXT DEFAULT ''"),
                ("heartbeat_at", "REAL"),
                ("lease_expires_at", "REAL"),
                ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
                ("max_retries", "INTEGER NOT NULL DEFAULT 2"),
                ("next_retry_at", "REAL"),
                ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
                ("error_code", "TEXT DEFAULT ''"),
                ("composition_id", "TEXT DEFAULT ''"),
                ("started_at", "REAL"),
                ("logs_json", "TEXT DEFAULT '[]'"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def}")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_styles (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    bg_color TEXT NOT NULL DEFAULT '#F3F4F7',
                    card_color TEXT NOT NULL DEFAULT '#FFFFFF',
                    ink_color TEXT NOT NULL DEFAULT '#11151C',
                    accent_color TEXT NOT NULL DEFAULT '#FF5500',
                    grid_style TEXT NOT NULL DEFAULT 'grid',
                    card_style TEXT NOT NULL DEFAULT 'elevated',
                    style_prompt TEXT NOT NULL DEFAULT '',
                    ref_image_name TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_user_styles_uid ON user_styles(user_id)")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS compositions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL DEFAULT '',
                    job_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    width INTEGER NOT NULL DEFAULT 1920,
                    height INTEGER NOT NULL DEFAULT 1080,
                    fps REAL NOT NULL DEFAULT 30.0,
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    renderer_backend TEXT NOT NULL DEFAULT 'pillow',
                    document_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_compositions_uid ON compositions(user_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_compositions_jid ON compositions(job_id)")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    UNIQUE(entity_type, entity_id, action)
                )
                """
            )

            # BUG FIX: Preserve S3-backed queued jobs across restarts so start() can re-queue them!
            # Only interrupt processing jobs or local-disk queued jobs whose temp file may be gone.
            now_iso = utc_now_iso()
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    stage = 'Interrupted by restart',
                    error = 'Server restarted while this job was processing.',
                    error_code = 'restart_interrupt',
                    worker_id = '',
                    lease_expires_at = NULL,
                    updated_at = ?
                WHERE (status = 'processing' AND (s3_input_key IS NULL OR s3_input_key = ''))
                   OR (status = 'queued' AND (s3_input_key IS NULL OR s3_input_key = ''))
                """,
                (now_iso,),
            )
            # Any S3-backed job that was mid-processing can safely return to queued state on restart
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'queued',
                    stage = 'Recovered after restart',
                    worker_id = '',
                    lease_expires_at = NULL,
                    updated_at = ?
                WHERE status = 'processing' AND s3_input_key != ''
                """,
                (now_iso,),
            )
            self._conn.commit()

    def _hydrate_from_postgres(self) -> None:
        """When DB_BACKEND=postgres, pull authoritative metadata into local SQLite read-cache on boot."""
        def _as_json(val) -> str:
            if val is None:
                return ""
            return val if isinstance(val, str) else json.dumps(val)

        try:
            for u in self.pg.fetch_all_table("users"):
                with self._lock:
                    self._conn.execute(
                        """
                        INSERT INTO users (id, email, name, password_hash, role, email_verified, created_at, last_login_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            email=excluded.email, name=excluded.name, password_hash=excluded.password_hash,
                            role=excluded.role, email_verified=excluded.email_verified, last_login_at=excluded.last_login_at
                        """,
                        (
                            u["id"], u["email"], u.get("name", ""), u.get("password_hash", ""),
                            u.get("role", "user"), 1 if u.get("email_verified", True) else 0,
                            str(u["created_at"]), str(u["last_login_at"]) if u.get("last_login_at") else None,
                        ),
                    )
                    self._conn.commit()
            for s in self.pg.fetch_all_table("sessions"):
                if float(s.get("expires_at") or 0.0) <= time.time():
                    continue
                with self._lock:
                    self._conn.execute(
                        """
                        INSERT INTO sessions (token_hash, user_id, created_at, expires_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(token_hash) DO UPDATE SET expires_at=excluded.expires_at
                        """,
                        (s["token_hash"], s["user_id"], str(s["created_at"]), float(s["expires_at"])),
                    )
                    self._conn.commit()
            for j in self.pg.fetch_all_table("jobs"):
                with self._lock:
                    self._conn.execute(
                        """
                        INSERT INTO jobs (
                            id, original_name, source_path, output_dir, options_json, status, progress,
                            stage, error, result_json, ai_credits_used, created_at, updated_at, expires_at,
                            user_id, user_email, ai_provider, ai_model, ai_tokens_used, estimated_cost_usd,
                            source_duration_sec, edited_duration_sec, elapsed_sec, output_size_mb,
                            retakes_removed, silence_removed_sec, mode, output_format, media_purged,
                            media_purged_at, s3_input_key, s3_output_keys_json, storage_backend,
                            worker_id, heartbeat_at, lease_expires_at, attempt_count, max_retries,
                            next_retry_at, cancel_requested, error_code, composition_id
                        ) VALUES (
                            ?, ?, '', '', ?, ?, ?,
                            ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?
                        )
                        ON CONFLICT(id) DO UPDATE SET
                            status=excluded.status, stage=excluded.stage, error=excluded.error,
                            result_json=excluded.result_json, media_purged=excluded.media_purged,
                            user_id=CASE WHEN excluded.user_id != '' THEN excluded.user_id ELSE jobs.user_id END,
                            user_email=CASE WHEN excluded.user_email != '' THEN excluded.user_email ELSE jobs.user_email END,
                            ai_provider=excluded.ai_provider, ai_model=excluded.ai_model,
                            ai_tokens_used=excluded.ai_tokens_used, estimated_cost_usd=excluded.estimated_cost_usd,
                            source_duration_sec=excluded.source_duration_sec, edited_duration_sec=excluded.edited_duration_sec,
                            elapsed_sec=excluded.elapsed_sec, output_size_mb=excluded.output_size_mb,
                            retakes_removed=excluded.retakes_removed, silence_removed_sec=excluded.silence_removed_sec,
                            mode=excluded.mode, output_format=excluded.output_format,
                            s3_input_key=excluded.s3_input_key, s3_output_keys_json=excluded.s3_output_keys_json,
                            worker_id=excluded.worker_id, heartbeat_at=excluded.heartbeat_at,
                            lease_expires_at=excluded.lease_expires_at, attempt_count=excluded.attempt_count,
                            composition_id=excluded.composition_id, updated_at=excluded.updated_at
                        """,
                        (
                            j["id"], j["original_name"], _as_json(j.get("options_json")) or "{}",
                            j["status"], 100.0 if j["status"] == "completed" else 0.0,
                            j["status"].title(), j.get("error"), _as_json(j.get("result_json")) or None,
                            int(j.get("ai_tokens_used") or 0), str(j["created_at"]), str(j["updated_at"]),
                            time.time(), j.get("user_id") or "", j.get("user_email") or "",
                            j.get("ai_provider") or "local", j.get("ai_model") or "",
                            int(j.get("ai_tokens_used") or 0), float(j.get("estimated_cost_usd") or 0.0),
                            float(j.get("source_duration_sec") or 0.0), float(j.get("edited_duration_sec") or 0.0),
                            float(j.get("elapsed_sec") or 0.0), float(j.get("output_size_mb") or 0.0),
                            int(j.get("retakes_removed") or 0), float(j.get("silence_removed_sec") or 0.0),
                            j.get("mode") or "auto_edit", j.get("output_format") or "16:9",
                            1 if j.get("media_purged") else 0,
                            str(j["media_purged_at"]) if j.get("media_purged_at") else None,
                            j.get("s3_input_key") or "", _as_json(j.get("s3_output_keys_json")),
                            j.get("storage_backend") or "local", j.get("worker_id") or "",
                            j.get("heartbeat_at"), j.get("lease_expires_at"),
                            int(j.get("attempt_count") or 0),
                            int(j.get("max_retries") if j.get("max_retries") is not None else 2),
                            j.get("next_retry_at"), 1 if j.get("cancel_requested") else 0,
                            j.get("error_code") or "", j.get("composition_id") or "",
                        ),
                    )
                    self._conn.commit()
            for st in self.pg.fetch_all_table("user_styles"):
                with self._lock:
                    self._conn.execute(
                        """
                        INSERT INTO user_styles (
                            id, user_id, name, bg_color, card_color, ink_color, accent_color,
                            grid_style, card_style, style_prompt, ref_image_name, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            name=excluded.name, bg_color=excluded.bg_color, card_color=excluded.card_color,
                            ink_color=excluded.ink_color, accent_color=excluded.accent_color,
                            grid_style=excluded.grid_style, card_style=excluded.card_style,
                            style_prompt=excluded.style_prompt, ref_image_name=excluded.ref_image_name
                        """,
                        (
                            st["id"], st["user_id"], st["name"], st["bg_color"], st["card_color"],
                            st["ink_color"], st["accent_color"], st["grid_style"], st["card_style"],
                            st.get("style_prompt", ""), st.get("ref_image_name"), str(st["created_at"]),
                        ),
                    )
                    self._conn.commit()
            for c in self.pg.fetch_all_table("compositions"):
                doc_str = _as_json(c.get("document_json")) or "{}"
                with self._lock:
                    self._conn.execute(
                        """
                        INSERT INTO compositions (
                            id, user_id, job_id, title, schema_version, width, height, fps,
                            duration_sec, renderer_backend, document_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            title=excluded.title, document_json=excluded.document_json,
                            duration_sec=excluded.duration_sec, renderer_backend=excluded.renderer_backend,
                            updated_at=excluded.updated_at
                        """,
                        (
                            c["id"], c.get("user_id", ""), c.get("job_id", ""), c.get("title", "Untitled"),
                            int(c.get("schema_version") or 1), int(c.get("width") or 1920),
                            int(c.get("height") or 1080), float(c.get("fps") or 30.0),
                            float(c.get("duration_sec") or 0.0), c.get("renderer_backend") or "pillow",
                            doc_str, str(c["created_at"]), str(c["updated_at"]),
                        ),
                    )
                    self._conn.commit()
            print("[pg_store] Hydrated local cache from PostgreSQL source of truth.", flush=True)
        except Exception as exc:
            print(f"[pg_store] Hydration warning: {exc}", flush=True)

    # ── Lifecycle & Worker Monitoring ─────────────────────────────────────────

    def start(self) -> None:
        self.cleanup_expired()
        self.reap_stale_jobs()
        if self.s3.enabled:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id FROM jobs WHERE status = 'queued' AND s3_input_key != '' ORDER BY created_at ASC"
                ).fetchall()
            for r in rows:
                self._queue.put(r["id"])
        for w in self._workers:
            w.start()
        self._cleaner.start()

    def stop(self) -> None:
        self._stop_event.set()
        for ev in list(self._cancel_events.values()):
            ev.set()
        for _ in self._workers:
            self._queue.put(None)
        for w in self._workers:
            w.join(timeout=3)
        self.pg.close()

    def list_workers(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._state_lock:
            out = []
            for wid, st in sorted(self._worker_state.items()):
                hb = float(st.get("heartbeat_at") or 0.0)
                out.append({
                    **st,
                    "age_sec": round(max(0.0, now - hb), 1) if hb else None,
                    "healthy": (now - hb) < self.lease_ttl_sec if hb else True,
                })
            return out

    def get_queue_status(self, user_id: str | None = None) -> dict:
        with self._lock:
            processing = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'processing'"
            ).fetchone()[0]
            queued = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'queued'"
            ).fetchone()[0]
            outbox_pending = self._conn.execute(
                "SELECT COUNT(*) FROM sync_outbox"
            ).fetchone()[0]
            user_active = 0
            if user_id:
                user_active = self._conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE user_id = ? AND status IN ('queued', 'processing')",
                    (user_id,),
                ).fetchone()[0]
        return {
            "active_workers": int(processing),
            "max_concurrent_jobs": self.max_concurrent_jobs,
            "queued_jobs": int(queued),
            "max_queue_size": self.max_queue_size,
            "max_active_per_user": self.max_active_per_user,
            "user_active_jobs": int(user_active),
            "queue_full": int(queued) >= self.max_queue_size,
            "s3_enabled": self.s3.enabled,
            "auto_retry": self.auto_retry,
            "job_timeout_sec": int(self.job_timeout_sec),
            "queue_timeout_sec": int(self.queue_timeout_sec),
            "pg_outbox_pending": int(outbox_pending),
            "instance_id": self.instance_id,
        }

    def check_queue_capacity(self, user_id: str = "") -> None:
        qs = self.get_queue_status(user_id=user_id or None)
        if qs["queued_jobs"] >= self.max_queue_size:
            raise QueueLimitError(
                f"Processing queue is full ({qs['queued_jobs']}/{self.max_queue_size}). Please try again in a few minutes."
            )
        if user_id and qs["user_active_jobs"] >= self.max_active_per_user:
            raise QueueLimitError(
                f"You already have {qs['user_active_jobs']} active/queued video(s) (limit: {self.max_active_per_user}). Wait for one to finish or cancel it."
            )

    def _queue_positions_map(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at ASC"
            ).fetchall()
        return {r["id"]: idx + 1 for idx, r in enumerate(rows)}

    # ── Sync Outbox (No Silent SQLite ↔ PG Divergence) ───────────────────────

    def _enqueue_outbox(self, entity_type: str, entity_id: str, action: str, err: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_outbox (entity_type, entity_id, action, attempts, last_error, created_at)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(entity_type, entity_id, action) DO UPDATE SET
                    attempts = attempts + 1,
                    last_error = excluded.last_error
                """,
                (entity_type, entity_id, action, err[:300], time.time()),
            )
            self._conn.commit()

    def flush_outbox(self, limit: int = 50) -> int:
        if not self.pg or not self.pg.enabled:
            return 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, entity_type, entity_id, action FROM sync_outbox ORDER BY created_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
        synced = 0
        for r in rows:
            ok = False
            et, eid, act = r["entity_type"], r["entity_id"], r["action"]
            if et == "job":
                if act == "delete":
                    ok = self.pg.delete_job(eid)
                else:
                    with self._lock:
                        jrow = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (eid,)).fetchone()
                    ok = self.pg.upsert_job(dict(jrow)) if jrow else True
            elif et == "style":
                if act == "delete":
                    ok = self.pg.delete_style(eid)
                else:
                    with self._lock:
                        srow = self._conn.execute("SELECT * FROM user_styles WHERE id = ?", (eid,)).fetchone()
                    ok = self.pg.upsert_style(dict(srow)) if srow else True
            elif et == "composition":
                if act == "delete":
                    ok = self.pg.delete_composition(eid)
                else:
                    with self._lock:
                        crow = self._conn.execute("SELECT * FROM compositions WHERE id = ?", (eid,)).fetchone()
                    ok = self.pg.upsert_composition(dict(crow)) if crow else True
            if ok:
                with self._lock:
                    self._conn.execute("DELETE FROM sync_outbox WHERE id = ?", (r["id"],))
                    self._conn.commit()
                synced += 1
        return synced

    def _sync_job_to_pg(self, job_id: str) -> None:
        if not self.pg or not self.pg.enabled:
            return
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return
        if not self.pg.upsert_job(dict(row)):
            self._enqueue_outbox("job", job_id, "upsert", self.pg.last_error)

    def _sync_all_to_postgres(self) -> None:
        if not self.pg or not self.pg.enabled:
            return
        u_cnt = self.auth.sync_all_to_pg()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs").fetchall()
            style_rows = self._conn.execute("SELECT * FROM user_styles").fetchall()
            comp_rows = self._conn.execute("SELECT * FROM compositions").fetchall()
        j_cnt = sum(1 for r in rows if self.pg.upsert_job(dict(r)))
        s_cnt = sum(1 for sr in style_rows if self.pg.upsert_style(dict(sr)))
        c_cnt = sum(1 for cr in comp_rows if self.pg.upsert_composition(dict(cr)))
        print(
            f"[pg_store] Synced {u_cnt} user(s), {j_cnt} job(s), {s_cnt} style(s), {c_cnt} composition(s) to PostgreSQL.",
            flush=True,
        )

    def _backfill_job_analytics(self) -> None:
        admin = self.auth.get_first_admin()
        admin_id = admin["id"] if admin else ""
        admin_email = admin["email"] if admin else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, user_id, options_json, result_json, ai_credits_used FROM jobs"
            ).fetchall()
            for r in rows:
                opts = json.loads(r["options_json"]) if r["options_json"] else {}
                res = json.loads(r["result_json"]) if r["result_json"] else {}
                es = res.get("edit_summary") or {}
                ai_dir = es.get("ai_director") or {}
                tokens = int(es.get("ai_tokens_used") or r["ai_credits_used"] or 0)
                prov = ai_dir.get("provider") or ("local" if tokens == 0 else opts.get("ai_provider") or "gemini")
                model = ai_dir.get("model") or ""
                cost = estimate_token_cost_usd(prov, model, tokens)
                src_dur = float((res.get("source_meta") or {}).get("duration") or es.get("orig_duration_sec") or 0.0)
                outs = res.get("outputs") or []
                out_dur = float(outs[0].get("duration_sec") or es.get("edited_duration_sec") or 0.0) if outs else 0.0
                out_mb = round(sum(float(o.get("size_mb") or 0.0) for o in outs), 2)
                elapsed = float(res.get("elapsed_sec") or es.get("elapsed_sec") or 0.0)
                retakes = int(es.get("retakes_removed") or 0)
                sil = float(es.get("silence_removed_sec") or 0.0)
                uid = r["user_id"] or admin_id
                if not r["user_id"]:
                    self._conn.execute(
                        """
                        UPDATE jobs SET
                            user_id = ?, user_email = ?, ai_provider = ?, ai_model = ?,
                            ai_tokens_used = ?, estimated_cost_usd = ?, source_duration_sec = ?,
                            edited_duration_sec = ?, elapsed_sec = ?, output_size_mb = ?,
                            retakes_removed = ?, silence_removed_sec = ?, mode = ?, output_format = ?
                        WHERE id = ?
                        """,
                        (
                            uid, admin_email, prov, model, tokens, cost, src_dur, out_dur,
                            elapsed, out_mb, retakes, sil,
                            opts.get("mode", "auto_edit"), opts.get("output_format", "16:9"), r["id"],
                        ),
                    )
            self._conn.commit()

    # ── User-Saved Custom Style Presets ────────────────────────────────────────

    def create_style(
        self,
        *,
        user_id: str,
        name: str,
        bg_color: str,
        card_color: str,
        ink_color: str,
        accent_color: str,
        grid_style: str = "grid",
        card_style: str = "elevated",
        style_prompt: str = "",
        ref_image_name: str | None = None,
        style_id: str | None = None,
    ) -> dict:
        sid = style_id or f"custom_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        row = {
            "id": sid,
            "user_id": user_id,
            "name": name.strip()[:50],
            "bg_color": bg_color,
            "card_color": card_color,
            "ink_color": ink_color,
            "accent_color": accent_color,
            "grid_style": grid_style if grid_style in {"grid", "blueprint", "dots", "none"} else "grid",
            "card_style": card_style if card_style in {"elevated", "bordered", "brutalist"} else "elevated",
            "style_prompt": (style_prompt or "").strip()[:600],
            "ref_image_name": ref_image_name,
            "created_at": now,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO user_styles (
                    id, user_id, name, bg_color, card_color, ink_color, accent_color,
                    grid_style, card_style, style_prompt, ref_image_name, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"], row["user_id"], row["name"], row["bg_color"], row["card_color"],
                    row["ink_color"], row["accent_color"], row["grid_style"], row["card_style"],
                    row["style_prompt"], row["ref_image_name"], row["created_at"],
                ),
            )
            self._conn.commit()
        if self.pg and self.pg.enabled and not self.pg.upsert_style(row):
            self._enqueue_outbox("style", sid, "upsert", self.pg.last_error)
        return row

    def list_styles(self, user_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM user_styles WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["custom"] = True
            d["bg"] = d["bg_color"]
            d["card"] = d["card_color"]
            d["ink"] = d["ink_color"]
            d["accent"] = d["accent_color"]
            d["ref_image_url"] = f"/api/styles/{d['id']}/ref" if d.get("ref_image_name") else None
            out.append(d)
        return out

    def get_style(self, style_id: str, user_id: str | None = None) -> dict | None:
        with self._lock:
            if user_id:
                row = self._conn.execute(
                    "SELECT * FROM user_styles WHERE id = ? AND user_id = ?",
                    (style_id, user_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM user_styles WHERE id = ?",
                    (style_id,),
                ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["custom"] = True
        return d

    def delete_style(self, style_id: str, user_id: str, is_admin: bool = False) -> bool:
        with self._lock:
            if is_admin:
                row = self._conn.execute("SELECT * FROM user_styles WHERE id = ?", (style_id,)).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM user_styles WHERE id = ? AND user_id = ?", (style_id, user_id)
                ).fetchone()
            if not row:
                return False
            self._conn.execute("DELETE FROM user_styles WHERE id = ?", (style_id,))
            self._conn.commit()
        if row["ref_image_name"]:
            img_path = self.styles_ref_dir / row["user_id"] / row["ref_image_name"]
            img_path.unlink(missing_ok=True)
        if self.pg and self.pg.enabled and not self.pg.delete_style(style_id):
            self._enqueue_outbox("style", style_id, "delete", self.pg.last_error)
        return True

    # ── Editable Compositions CRUD (Zero Extra AI Calls!) ─────────────────────

    def save_composition(
        self,
        document: dict[str, Any],
        *,
        user_id: str = "",
        job_id: str = "",
        comp_id: str | None = None,
    ) -> dict[str, Any]:
        from scene_schema import Composition

        validated = Composition.model_validate(document)
        cid = comp_id or validated.id or f"cmp_{uuid.uuid4().hex[:10]}"
        validated.id = cid
        validated.recompute_duration()
        now = utc_now_iso()
        doc_json = validated.model_dump()

        with self._lock:
            existing = self._conn.execute("SELECT created_at, user_id, job_id FROM compositions WHERE id = ?", (cid,)).fetchone()
            created_at = existing["created_at"] if existing else now
            owner_uid = user_id or (existing["user_id"] if existing else "")
            linked_jid = job_id or (existing["job_id"] if existing else "")
            row = {
                "id": cid,
                "user_id": owner_uid,
                "job_id": linked_jid,
                "title": validated.title[:120],
                "schema_version": validated.version,
                "width": validated.width,
                "height": validated.height,
                "fps": validated.fps,
                "duration_sec": validated.duration_sec,
                "renderer_backend": validated.renderer_backend,
                "document_json": json.dumps(doc_json),
                "created_at": created_at,
                "updated_at": now,
            }
            self._conn.execute(
                """
                INSERT INTO compositions (
                    id, user_id, job_id, title, schema_version, width, height, fps,
                    duration_sec, renderer_backend, document_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    schema_version = excluded.schema_version,
                    width = excluded.width,
                    height = excluded.height,
                    fps = excluded.fps,
                    duration_sec = excluded.duration_sec,
                    renderer_backend = excluded.renderer_backend,
                    document_json = excluded.document_json,
                    updated_at = excluded.updated_at
                """,
                (
                    row["id"], row["user_id"], row["job_id"], row["title"],
                    row["schema_version"], row["width"], row["height"], row["fps"],
                    row["duration_sec"], row["renderer_backend"], row["document_json"],
                    row["created_at"], row["updated_at"],
                ),
            )
            self._conn.commit()
        if self.pg and self.pg.enabled and not self.pg.upsert_composition(row):
            self._enqueue_outbox("composition", cid, "upsert", self.pg.last_error)
        return self.get_composition(cid) or {}

    def get_composition(self, comp_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM compositions WHERE id = ?", (comp_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["document"] = json.loads(d.pop("document_json") or "{}")
        return d

    def list_compositions(self, user_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if user_id:
                rows = self._conn.execute(
                    "SELECT id, user_id, job_id, title, schema_version, width, height, fps, duration_sec, renderer_backend, created_at, updated_at FROM compositions WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, user_id, job_id, title, schema_version, width, height, fps, duration_sec, renderer_backend, created_at, updated_at FROM compositions ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def delete_composition(self, comp_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM compositions WHERE id = ?", (comp_id,))
            self._conn.commit()
            deleted = cur.rowcount > 0
        if deleted:
            self.cache.invalidate_composition(comp_id)
            if self.pg and self.pg.enabled and not self.pg.delete_composition(comp_id):
                self._enqueue_outbox("composition", comp_id, "delete", self.pg.last_error)
        return deleted

    # ── Job Lifecycle, Atomic Claiming, Leases, Retries ───────────────────────

    def create_job(
        self,
        original_name: str,
        source_path: Path,
        options: ProcessOptions,
        ai_api_key: str = "",
        user: dict | None = None,
        s3_input_key: str = "",
        max_retries: int | None = None,
    ) -> dict:
        uid = (user or {}).get("id", "")
        self.check_queue_capacity(user_id=uid)

        job_id = uuid.uuid4().hex[:12]
        out_dir = self.outputs_dir / job_id
        out_dir.mkdir(parents=True, exist_ok=True)
        now = utc_now_iso()
        expires_at = time.time() + self.file_retention_minutes * 60
        storage_backend = "s3" if s3_input_key else "local"
        retries = self.default_max_retries if max_retries is None else max(0, int(max_retries))

        options_dict = {
            "output_format": options.output_format,
            "framing": options.framing,
            "mode": options.mode,
            "max_clips": options.max_clips,
            "clip_len": options.clip_len,
            "custom_clips": options.custom_clips,
            "normalize_audio": options.normalize_audio,
            "quality": options.quality,
            "pad_color": options.pad_color,
            "theme_id": options.theme_id,
            "headline": options.headline,
            "keywords": options.keywords,
            "broll_category": options.broll_category,
            "include_broll": options.include_broll,
            "enable_zooms": options.enable_zooms,
            "enable_sfx": options.enable_sfx,
            "trim_silences": options.trim_silences,
            "enable_subtitles": options.enable_subtitles,
            "export_srt": options.export_srt,
            "ai_provider": options.ai_provider,
            "edit_prompt": options.edit_prompt,
            "layout_style": options.layout_style,
        }

        uemail = (user or {}).get("email", "")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    id, original_name, source_path, output_dir, options_json,
                    status, progress, stage, ai_credits_used, created_at, updated_at, expires_at,
                    user_id, user_email, ai_provider, mode, output_format,
                    s3_input_key, storage_backend, max_retries
                ) VALUES (?, ?, ?, ?, ?, 'queued', 0, 'Queued', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id, original_name, str(source_path), str(out_dir), json.dumps(options_dict),
                    now, now, expires_at, uid, uemail,
                    options.ai_provider if options.ai_provider != "off" else "local",
                    options.mode, options.output_format, s3_input_key, storage_backend, retries,
                ),
            )
            self._conn.commit()

        if ai_api_key:
            self._ephemeral_ai_keys[job_id] = ai_api_key
        self._sync_job_to_pg(job_id)
        self._queue.put(job_id)
        return self.get_job(job_id) or {}

    def claim_job(self, job_id: str, worker_id: str) -> dict | None:
        """
        Atomically transition a job from 'queued' -> 'processing' for this worker_id.
        Returns the claimed row dict or None if already claimed / cancelled / waiting retry backoff.
        """
        now_ts = time.time()
        lease_exp = now_ts + self.lease_ttl_sec
        now_iso = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE jobs
                SET status = 'processing',
                    worker_id = ?,
                    heartbeat_at = ?,
                    lease_expires_at = ?,
                    started_at = ?,
                    logs_json = ?,
                    attempt_count = attempt_count + 1,
                    cancel_requested = 0,
                    progress = CASE WHEN progress < 1 THEN 1 ELSE progress END,
                    stage = 'Preparing video',
                    updated_at = ?
                WHERE id = ?
                  AND status = 'queued'
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                """,
                (
                    worker_id,
                    now_ts,
                    lease_exp,
                    now_ts,
                    json.dumps([{"elapsed_sec": 0.0, "pct": 1, "stage": f"Started on worker {worker_id.split('-')[-1]}"}]),
                    now_iso,
                    job_id,
                    now_ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def _heartbeat_job(self, job_id: str, worker_id: str) -> None:
        now_ts = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET heartbeat_at = ?, lease_expires_at = ? WHERE id = ? AND worker_id = ? AND status = 'processing'",
                (now_ts, now_ts + self.lease_ttl_sec, job_id, worker_id),
            )
            self._conn.commit()
        with self._state_lock:
            if worker_id in self._worker_state:
                self._worker_state[worker_id]["heartbeat_at"] = now_ts

    def reap_stale_jobs(self) -> int:
        """Recover jobs stuck in 'processing' whose worker lease expired (dead worker recovery)."""
        now_ts = time.time()
        now_iso = utc_now_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, attempt_count, max_retries, s3_input_key, source_path
                FROM jobs
                WHERE status = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
                """,
                (now_ts,),
            ).fetchall()
        recovered = 0
        for r in rows:
            jid = r["id"]
            can_retry = (
                self.auto_retry
                and int(r["attempt_count"] or 0) <= int(r["max_retries"] if r["max_retries"] is not None else 2)
                and (bool(r["s3_input_key"]) or Path(r["source_path"]).is_file())
            )
            if can_retry:
                delay = min(60.0, 2.0 ** max(0, int(r["attempt_count"] or 1)))
                with self._lock:
                    self._conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'queued',
                            stage = 'Recovered (retrying)',
                            worker_id = '',
                            lease_expires_at = NULL,
                            next_retry_at = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now_ts + delay, now_iso, jid),
                    )
                    self._conn.commit()
                self._queue.put(jid)
            else:
                with self._lock:
                    self._conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed',
                            stage = 'Worker lease expired',
                            error = 'Worker stopped responding and retries were exhausted.',
                            error_code = 'worker_timeout',
                            worker_id = '',
                            lease_expires_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now_iso, jid),
                    )
                    self._conn.commit()
            self._sync_job_to_pg(jid)
            recovered += 1

        # Also expire jobs stuck waiting in the queue past queue_timeout_sec
        with self._lock:
            q_rows = self._conn.execute(
                "SELECT id, created_at, source_path, s3_input_key FROM jobs WHERE status = 'queued'"
            ).fetchall()
        for qr in q_rows:
            try:
                created_dt = datetime.fromisoformat(str(qr["created_at"]))
                age_sec = time.time() - created_dt.timestamp()
            except Exception:
                continue
            if age_sec < self.queue_timeout_sec:
                continue
            qjid = qr["id"]
            with self._lock:
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        stage = 'Queue timeout',
                        error = ?,
                        error_code = 'queue_timeout',
                        worker_id = '',
                        lease_expires_at = NULL,
                        media_purged = 1,
                        media_purged_at = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'queued'
                    """,
                    (
                        f"Timed out waiting in queue after {int(self.queue_timeout_sec)}s.",
                        now_iso,
                        now_iso,
                        qjid,
                    ),
                )
                self._conn.commit()
            self._ephemeral_ai_keys.pop(qjid, None)
            src = Path(qr["source_path"])
            if src.exists():
                src.unlink(missing_ok=True)
            if qr["s3_input_key"] and self.s3.enabled:
                self.s3.delete_object(qr["s3_input_key"])
            self._sync_job_to_pg(qjid)
            recovered += 1

        return recovered

    def _row_to_dict(self, row: sqlite3.Row, queue_pos: dict[str, int] | None = None) -> dict:
        result = json.loads(row["result_json"]) if row["result_json"] else None
        options = json.loads(row["options_json"]) if row["options_json"] else {}
        s3_outputs = json.loads(row["s3_output_keys_json"]) if row["s3_output_keys_json"] else {}
        pos = (queue_pos or {}).get(row["id"]) if row["status"] == "queued" else None
        s3_in = row["s3_input_key"] or ""
        src_exists = bool(row["source_path"]) and Path(row["source_path"]).is_file()
        can_manual_retry = (
            row["status"] in ("failed", "cancelled")
            and not bool(row["media_purged"])
            and (bool(s3_in) or src_exists)
        )
        try:
            logs_list = json.loads(row["logs_json"] or "[]") if "logs_json" in row.keys() else []
        except Exception:
            logs_list = []
        started_ts = row["started_at"] if "started_at" in row.keys() else None
        elapsed_saved = float(row["elapsed_sec"] or 0.0)
        if row["status"] == "processing" and started_ts:
            elapsed_live = round(max(0.0, time.time() - float(started_ts)), 1)
        elif elapsed_saved > 0:
            elapsed_live = round(elapsed_saved, 1)
        elif started_ts:
            try:
                upd_dt = datetime.fromisoformat(str(row["updated_at"]))
                elapsed_live = round(max(0.0, upd_dt.timestamp() - float(started_ts)), 1)
            except Exception:
                elapsed_live = 0.0
        else:
            elapsed_live = 0.0
        has_ckpt = bool(row["output_dir"]) and (Path(row["output_dir"]) / "_checkpoint").is_dir()
        return {
            "id": row["id"],
            "original_name": row["original_name"],
            "options": options,
            "status": row["status"],
            "progress": row["progress"],
            "stage": row["stage"],
            "queue_position": pos,
            "storage_backend": row["storage_backend"] or "local",
            "s3_outputs": s3_outputs,
            "error": row["error"],
            "error_code": row["error_code"] or "",
            "can_retry": can_manual_retry,
            "has_checkpoint": has_ckpt,
            "started_at": started_ts,
            "elapsed_live_sec": elapsed_live,
            "logs": logs_list,
            "worker_id": row["worker_id"] or "",
            "heartbeat_at": row["heartbeat_at"],
            "attempt_count": int(row["attempt_count"] or 0),
            "max_retries": int(row["max_retries"] if row["max_retries"] is not None else 2),
            "cancel_requested": bool(row["cancel_requested"]),
            "composition_id": row["composition_id"] or "",
            "result": result,
            "ai_credits_used": row["ai_credits_used"],
            "ai_tokens_used": row["ai_tokens_used"],
            "ai_provider": row["ai_provider"],
            "ai_model": row["ai_model"],
            "estimated_cost_usd": round(float(row["estimated_cost_usd"] or 0.0), 6),
            "user_id": row["user_id"],
            "user_email": row["user_email"],
            "source_duration_sec": round(float(row["source_duration_sec"] or 0.0), 2),
            "edited_duration_sec": round(float(row["edited_duration_sec"] or 0.0), 2),
            "elapsed_sec": round(float(row["elapsed_sec"] or 0.0), 2),
            "output_size_mb": round(float(row["output_size_mb"] or 0.0), 2),
            "retakes_removed": int(row["retakes_removed"] or 0),
            "silence_removed_sec": round(float(row["silence_removed_sec"] or 0.0), 2),
            "media_purged": bool(row["media_purged"]),
            "media_purged_at": row["media_purged_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
        }

    def get_job(self, job_id: str) -> dict | None:
        qpos = self._queue_positions_map()
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row, queue_pos=qpos) if row else None

    def get_job_paths(self, job_id: str) -> tuple[Path, Path] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if not row:
            return None
        return Path(row["source_path"]), Path(row["output_dir"])

    def list_jobs(self, limit: int = 20, user_id: str | None = None) -> list[dict]:
        qpos = self._queue_positions_map()
        with self._lock:
            if user_id:
                rows = self._conn.execute(
                    "SELECT * FROM jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._row_to_dict(r, queue_pos=qpos) for r in rows]

    def cancel_job(self, job_id: str) -> bool:
        """Cancel a queued job immediately OR cooperatively signal an active processing job."""
        with self._lock:
            row = self._conn.execute(
                "SELECT status, source_path, s3_input_key FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row or row["status"] not in ("queued", "processing"):
                return False
            now = utc_now_iso()
            if row["status"] == "queued":
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled', stage = 'Cancelled', error_code = 'cancelled',
                        cancel_requested = 1, media_purged = 1, media_purged_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, job_id),
                )
                self._conn.commit()
                self._ephemeral_ai_keys.pop(job_id, None)
                src = Path(row["source_path"])
                if src.exists():
                    src.unlink(missing_ok=True)
                if row["s3_input_key"] and self.s3.enabled:
                    self.s3.delete_object(row["s3_input_key"])
                self._sync_job_to_pg(job_id)
                return True

            # Cooperative cancellation for actively running job
            self._conn.execute(
                "UPDATE jobs SET cancel_requested = 1, stage = 'Cancelling...', updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._conn.commit()
        ev = self._cancel_events.get(job_id)
        if ev is not None:
            ev.set()
        self._sync_job_to_pg(job_id)
        return True

    def retry_job(self, job_id: str, *, ai_api_key: str = "", user_id: str = "") -> dict | None:
        """Manually re-queue a failed or cancelled job if its source file is still available."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if not row:
            return None
        if row["status"] not in ("failed", "cancelled"):
            raise ValueError("Only failed or cancelled jobs can be retried.")
        s3_in = row["s3_input_key"] or ""
        src_path = Path(row["source_path"]) if row["source_path"] else None
        if bool(row["media_purged"]) or (not s3_in and not (src_path and src_path.is_file())):
            raise ValueError("Source video file is no longer available. Please upload it again.")

        self.check_queue_capacity(user_id=user_id or row["user_id"] or "")
        now = utc_now_iso()
        new_exp = time.time() + self.file_retention_minutes * 60
        has_ckpt = bool(row["output_dir"]) and (Path(row["output_dir"]) / "_checkpoint").is_dir()
        retry_stage = "Queued (resume from checkpoint)" if has_ckpt else "Queued (manual retry)"
        with self._lock:
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'queued',
                    progress = 0,
                    stage = ?,
                    error = NULL,
                    error_code = '',
                    cancel_requested = 0,
                    worker_id = '',
                    lease_expires_at = NULL,
                    next_retry_at = NULL,
                    started_at = NULL,
                    logs_json = '[]',
                    expires_at = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ('failed', 'cancelled')
                """,
                (retry_stage, new_exp, now, job_id),
            )
            self._conn.commit()
        if ai_api_key:
            self._ephemeral_ai_keys[job_id] = ai_api_key
        self._sync_job_to_pg(job_id)
        self._queue.put(job_id)
        return self.get_job(job_id)

    def get_analytics(
        self,
        *,
        scope_user_id: str | None = None,
        scope_user_email: str | None = None,
        filter_user_id: str | None = None,
        filter_provider: str | None = None,
        filter_status: str | None = None,
        limit: int = 200,
    ) -> dict:
        clauses: list[str] = []
        params: list = []
        if scope_user_id and scope_user_email:
            clauses.append("(user_id = ? OR (LOWER(user_email) = LOWER(?) AND user_email != ''))")
            params.extend([scope_user_id, scope_user_email])
        elif scope_user_id or filter_user_id:
            clauses.append("user_id = ?")
            params.append(scope_user_id or filter_user_id)
        if filter_provider and filter_provider != "all":
            clauses.append("ai_provider = ?")
            params.append(filter_provider)
        if filter_status and filter_status != "all":
            clauses.append("status = ?")
            params.append(filter_status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where_sql} ORDER BY created_at DESC LIMIT ?",
                params + [limit],
            ).fetchall()
            comp_count = self._conn.execute(
                "SELECT COUNT(*) FROM compositions WHERE user_id = ?" if scope_user_id else "SELECT COUNT(*) FROM compositions",
                (scope_user_id,) if scope_user_id else (),
            ).fetchone()[0]

        total_videos = len(rows)
        completed = 0
        failed = 0
        local_videos = 0
        ai_videos = 0
        total_tokens = 0
        total_cost = 0.0
        total_silence = 0.0
        total_retakes = 0
        total_render_sec = 0.0
        daily_map: dict[str, dict] = {}
        user_map: dict[str, dict] = {}
        videos: list[dict] = []

        for r in rows:
            st = r["status"]
            if st == "completed":
                completed += 1
            elif st == "failed":
                failed += 1
            tokens = int(r["ai_tokens_used"] or 0)
            cost = float(r["estimated_cost_usd"] or 0.0)
            prov = r["ai_provider"] or "local"
            if tokens > 0 or prov in ("gemini", "claude", "openai", "groq", "deepseek", "openrouter", "mistral", "xai"):
                ai_videos += 1
            else:
                local_videos += 1
            total_tokens += tokens
            total_cost += cost
            total_silence += float(r["silence_removed_sec"] or 0.0)
            total_retakes += int(r["retakes_removed"] or 0)
            total_render_sec += float(r["elapsed_sec"] or 0.0)

            day = (r["created_at"] or "")[:10]
            if day:
                d_entry = daily_map.setdefault(day, {"date": day, "videos": 0, "tokens": 0, "cost_usd": 0.0})
                d_entry["videos"] += 1
                d_entry["tokens"] += tokens
                d_entry["cost_usd"] = round(d_entry["cost_usd"] + cost, 6)

            u_key = r["user_email"] or r["user_id"] or "Unknown"
            u_entry = user_map.setdefault(
                u_key,
                {"user_id": r["user_id"] or "", "user_email": u_key, "videos": 0, "tokens": 0, "cost_usd": 0.0},
            )
            u_entry["videos"] += 1
            u_entry["tokens"] += tokens
            u_entry["cost_usd"] = round(u_entry["cost_usd"] + cost, 6)

            videos.append({
                "id": r["id"],
                "original_name": r["original_name"],
                "user_id": r["user_id"] or "",
                "user_email": u_key,
                "status": st,
                "mode": r["mode"] or "auto_edit",
                "output_format": r["output_format"] or "16:9",
                "source_duration_sec": round(float(r["source_duration_sec"] or 0.0), 2),
                "edited_duration_sec": round(float(r["edited_duration_sec"] or 0.0), 2),
                "silence_removed_sec": round(float(r["silence_removed_sec"] or 0.0), 2),
                "retakes_removed": int(r["retakes_removed"] or 0),
                "ai_provider": prov,
                "ai_model": r["ai_model"] or "",
                "ai_tokens_used": tokens,
                "estimated_cost_usd": round(cost, 6),
                "elapsed_sec": round(float(r["elapsed_sec"] or 0.0), 2),
                "output_size_mb": round(float(r["output_size_mb"] or 0.0), 2),
                "media_purged": bool(r["media_purged"]),
                "composition_id": r["composition_id"] or "",
                "created_at": r["created_at"],
            })

        daily = sorted(daily_map.values(), key=lambda x: x["date"])[-14:]
        by_user = sorted(user_map.values(), key=lambda x: (-x["tokens"], -x["videos"]))
        return {
            "summary": {
                "total_videos": total_videos,
                "completed_videos": completed,
                "failed_videos": failed,
                "local_videos": local_videos,
                "ai_videos": ai_videos,
                "editor_projects": int(comp_count or 0),
                "total_tokens": total_tokens,
                "total_cost_usd": round(total_cost, 6),
                "total_silence_saved_sec": round(total_silence, 1),
                "total_retakes_removed": total_retakes,
                "total_render_sec": round(total_render_sec, 1),
            },
            "daily": daily,
            "by_user": by_user,
            "videos": videos,
        }

    def purge_job_media(self, job_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir, s3_input_key, s3_output_keys_json FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row:
                return False
            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            s3_in = row["s3_input_key"] or ""
            s3_outs = json.loads(row["s3_output_keys_json"]) if row["s3_output_keys_json"] else {}
            now = utc_now_iso()
            self._conn.execute(
                "UPDATE jobs SET media_purged = 1, media_purged_at = ?, s3_input_key = '', s3_output_keys_json = '', updated_at = ? WHERE id = ?",
                (now, now, job_id),
            )
            self._conn.commit()

        if src.exists():
            src.unlink(missing_ok=True)
        try:
            if src.resolve().parent != self.uploads_dir.resolve() and self.uploads_dir.resolve() in src.resolve().parents and src.parent.exists():
                shutil.rmtree(src.parent, ignore_errors=True)
        except Exception:
            pass
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        if self.s3.enabled:
            if s3_in:
                self.s3.delete_object(s3_in)
            for k in s3_outs.values():
                self.s3.delete_object(k)
        self._sync_job_to_pg(job_id)
        return True

    def delete_job(self, job_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir, s3_input_key, s3_output_keys_json FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row:
                return False
            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            s3_in = row["s3_input_key"] or ""
            s3_outs = json.loads(row["s3_output_keys_json"]) if row["s3_output_keys_json"] else {}
            self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            self._conn.commit()

        if src.exists():
            src.unlink(missing_ok=True)
        try:
            if src.resolve().parent != self.uploads_dir.resolve() and self.uploads_dir.resolve() in src.resolve().parents and src.parent.exists():
                shutil.rmtree(src.parent, ignore_errors=True)
        except Exception:
            pass
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        if self.s3.enabled:
            if s3_in:
                self.s3.delete_object(s3_in)
            for k in s3_outs.values():
                self.s3.delete_object(k)
        if self.pg and self.pg.enabled and not self.pg.delete_job(job_id):
            self._enqueue_outbox("job", job_id, "delete", self.pg.last_error)
        return True

    def _update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress: float | None = None,
        stage: str | None = None,
        error: str | None = None,
        error_code: str | None = None,
        result: dict | None = None,
        ai_credits_used: int | None = None,
        composition_id: str | None = None,
        clear_lease: bool = False,
        analytics: dict | None = None,
    ) -> None:
        fields = ["updated_at = ?"]
        values: list = [utc_now_iso()]
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if progress is not None:
            fields.append("progress = ?")
            values.append(progress)
        if stage is not None:
            fields.append("stage = ?")
            values.append(stage)
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        if error_code is not None:
            fields.append("error_code = ?")
            values.append(error_code)
        if composition_id is not None:
            fields.append("composition_id = ?")
            values.append(composition_id)
        if clear_lease:
            fields.extend(["worker_id = ''", "lease_expires_at = NULL"])
        if result is not None:
            fields.append("result_json = ?")
            values.append(json.dumps(result))
        if ai_credits_used is not None:
            fields.append("ai_credits_used = ?")
            values.append(int(ai_credits_used))
        if analytics:
            for col in (
                "ai_provider", "ai_model", "ai_tokens_used", "estimated_cost_usd",
                "source_duration_sec", "edited_duration_sec", "elapsed_sec",
                "output_size_mb", "retakes_removed", "silence_removed_sec",
            ):
                if col in analytics:
                    fields.append(f"{col} = ?")
                    values.append(analytics[col])
        with self._lock:
            if stage is not None:
                lrow = self._conn.execute(
                    "SELECT started_at, logs_json, progress FROM jobs WHERE id = ?", (job_id,)
                ).fetchone()
                if lrow:
                    try:
                        entries = json.loads(lrow["logs_json"] or "[]")
                    except Exception:
                        entries = []
                    st_ts = lrow["started_at"] or time.time()
                    el_s = round(max(0.0, time.time() - float(st_ts)), 1)
                    pct_val = round(float(progress if progress is not None else (lrow["progress"] or 0.0)), 1)
                    # Collapse repeating frame-counter ticks (e.g. "Compositing motion graphics (...)") into 1 updating row
                    prefix = stage.split("(", 1)[0].strip()
                    if entries and str(entries[-1].get("stage", "")).split("(", 1)[0].strip() == prefix:
                        entries[-1] = {"elapsed_sec": el_s, "pct": pct_val, "stage": stage}
                    else:
                        entries.append({"elapsed_sec": el_s, "pct": pct_val, "stage": stage})
                        if len(entries) > 120:
                            entries = entries[-120:]
                    fields.append("logs_json = ?")
                    values.append(json.dumps(entries))
            values.append(job_id)
            self._conn.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?", values)
            self._conn.commit()
        if status in ("completed", "failed", "cancelled"):
            self._sync_job_to_pg(job_id)

    def _worker_loop(self, worker_id: str) -> None:
        with self._state_lock:
            self._worker_state[worker_id] = {
                "worker_id": worker_id,
                "status": "idle",
                "current_job_id": None,
                "heartbeat_at": time.time(),
            }
        while not self._stop_event.is_set():
            try:
                job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                with self._state_lock:
                    self._worker_state[worker_id].update({"status": "idle", "current_job_id": None, "heartbeat_at": time.time()})
                continue
            if job_id is None:
                break

            row = self.claim_job(job_id, worker_id)
            if not row:
                # Already claimed by another worker, cancelled, or waiting backoff timer
                continue

            cancel_event = threading.Event()
            timed_out = threading.Event()
            self._cancel_events[job_id] = cancel_event
            hb_stop = threading.Event()

            def _on_job_timeout(_jid: str = job_id) -> None:
                timed_out.set()
                cancel_event.set()
                print(f"[jobs] Job {_jid} exceeded JOB_TIMEOUT_SEC={int(self.job_timeout_sec)}s — terminating.", flush=True)

            job_timer = threading.Timer(self.job_timeout_sec, _on_job_timeout)
            job_timer.daemon = True
            job_timer.start()

            def _hb_loop(_jid: str = job_id, _wid: str = worker_id) -> None:
                while not hb_stop.wait(self.heartbeat_interval_sec):
                    self._heartbeat_job(_jid, _wid)

            hb_thread = threading.Thread(target=_hb_loop, daemon=True)
            hb_thread.start()
            with self._state_lock:
                self._worker_state[worker_id].update({"status": "busy", "current_job_id": job_id, "heartbeat_at": time.time()})

            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            orig_name = str(row["original_name"])
            s3_input_key = str(row["s3_input_key"] or "")
            opts_data = json.loads(row["options_json"])
            options = ProcessOptions(**opts_data)

            def _on_progress(pct: float, stage: str, _jid: str = job_id) -> None:
                self._update_job(_jid, progress=pct, stage=stage)

            try:
                if s3_input_key and self.s3.enabled:
                    self._update_job(job_id, progress=2, stage="Downloading input from S3")
                    src = self.uploads_dir / f"s3_{job_id}_{Path(orig_name).name}"
                    self.s3.download_file(s3_input_key, src)

                ephemeral_key = self._ephemeral_ai_keys.pop(job_id, "")
                custom_theme_dict = None
                style_prompt_str = ""
                if options.theme_id.startswith("custom_"):
                    st_row = self.get_style(options.theme_id, user_id=row["user_id"] or None)
                    if st_row:
                        custom_theme_dict = st_row
                        style_prompt_str = st_row.get("style_prompt") or ""

                result = process_video_job(
                    source_path=src,
                    output_dir=out_dir,
                    original_name=orig_name,
                    options=options,
                    on_progress=_on_progress,
                    ai_api_key=ephemeral_key,
                    custom_theme=custom_theme_dict,
                    style_prompt=style_prompt_str,
                    cancel_event=cancel_event,
                )

                if cancel_event.is_set():
                    raise JobCancelledError("Job cancelled by user.")

                # Auto-save editable Composition JSON so the user can tweak/re-export with 0 AI credits!
                es = result.get("edit_summary") or {}
                comp_id = ""
                if isinstance(es.get("composition"), dict):
                    try:
                        saved_comp = self.save_composition(
                            es["composition"],
                            user_id=row.get("user_id") or "",
                            job_id=job_id,
                        )
                        comp_id = saved_comp.get("id", "")
                        result["composition_id"] = comp_id
                        # Keep job result_json lean (composition lives in compositions table)
                        es.pop("composition", None)
                    except Exception as cexc:
                        print(f"[jobs] Composition persist warning: {cexc}", flush=True)

                s3_output_keys: dict[str, str] = {}
                if self.s3.enabled:
                    self._update_job(job_id, progress=96, stage="Uploading result to S3")
                    for fpath in sorted(out_dir.iterdir()):
                        if fpath.is_file() and fpath.suffix.lower() in {".mp4", ".srt"}:
                            ctype = "application/x-subrip" if fpath.suffix.lower() == ".srt" else "video/mp4"
                            s3_key = self.s3.upload_file(fpath, f"outputs/{job_id}/{fpath.name}", content_type=ctype)
                            s3_output_keys[fpath.name] = s3_key
                    if s3_input_key:
                        self.s3.delete_object(s3_input_key)
                    shutil.rmtree(out_dir, ignore_errors=True)
                    with self._lock:
                        self._conn.execute(
                            "UPDATE jobs SET s3_input_key = '', s3_output_keys_json = ?, storage_backend = 's3' WHERE id = ?",
                            (json.dumps(s3_output_keys), job_id),
                        )
                        self._conn.commit()

                ai_dir = es.get("ai_director") or {}
                tokens = int(result.get("ai_credits_used") or es.get("ai_tokens_used") or 0)
                prov = ai_dir.get("provider") if ai_dir.get("used") else "local"
                model = ai_dir.get("model") if ai_dir.get("used") else ""
                outs = result.get("outputs") or []
                analytics_payload = {
                    "ai_provider": prov or "local",
                    "ai_model": model or "",
                    "ai_tokens_used": tokens,
                    "estimated_cost_usd": estimate_token_cost_usd(prov or "", model or "", tokens),
                    "source_duration_sec": float((result.get("source_meta") or {}).get("duration") or es.get("orig_duration_sec") or 0.0),
                    "edited_duration_sec": float(outs[0].get("duration_sec") or es.get("edited_duration_sec") or 0.0) if outs else 0.0,
                    "elapsed_sec": float(result.get("elapsed_sec") or es.get("elapsed_sec") or 0.0),
                    "output_size_mb": round(sum(float(o.get("size_mb") or 0.0) for o in outs), 2),
                    "retakes_removed": int(es.get("retakes_removed") or 0),
                    "silence_removed_sec": float(es.get("silence_removed_sec") or 0.0),
                }
                self._update_job(
                    job_id,
                    status="completed",
                    progress=100,
                    stage="Completed",
                    result=result,
                    ai_credits_used=tokens,
                    composition_id=comp_id,
                    clear_lease=True,
                    analytics=analytics_payload,
                )
                if src.exists():
                    src.unlink(missing_ok=True)
            except Exception as exc:
                self._ephemeral_ai_keys.pop(job_id, None)
                if cancel_event.is_set() or isinstance(exc, JobCancelledError):
                    if timed_out.is_set():
                        self._update_job(
                            job_id,
                            status="failed",
                            stage="Timed out",
                            error=f"Job exceeded the {int(self.job_timeout_sec)}s execution timeout and was stopped automatically.",
                            error_code="job_timeout",
                            clear_lease=True,
                        )
                        # Keep S3/local source until retention expires so user can click Retry manually
                        if s3_input_key and src.name.startswith(f"s3_{job_id}_") and src.exists():
                            src.unlink(missing_ok=True)
                    else:
                        self._update_job(
                            job_id,
                            status="cancelled",
                            stage="Cancelled",
                            error="Job cancelled by user.",
                            error_code="cancelled",
                            clear_lease=True,
                        )
                        if src.exists():
                            src.unlink(missing_ok=True)
                        if s3_input_key and self.s3.enabled:
                            self.s3.delete_object(s3_input_key)
                else:
                    attempts = int(row.get("attempt_count") or 1)
                    max_r = int(row.get("max_retries") if row.get("max_retries") is not None else self.default_max_retries)
                    can_retry = (
                        self.auto_retry
                        and _is_transient_error(exc)
                        and attempts <= max_r
                        and (bool(s3_input_key) or src.is_file())
                    )
                    if can_retry:
                        backoff = min(60.0, 2.0 ** attempts)
                        with self._lock:
                            self._conn.execute(
                                """
                                UPDATE jobs
                                SET status = 'queued',
                                    stage = ?,
                                    error = ?,
                                    error_code = ?,
                                    worker_id = '',
                                    lease_expires_at = NULL,
                                    next_retry_at = ?,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    f"Retrying in {int(backoff)}s (attempt {attempts}/{max_r})",
                                    str(exc)[:400],
                                    _classify_error(exc),
                                    time.time() + backoff,
                                    utc_now_iso(),
                                    job_id,
                                ),
                            )
                            self._conn.commit()
                        print(
                            f"[jobs] Retrying job {job_id} in {int(backoff)}s (attempt {attempts}/{max_r}): {str(exc)[:200]}",
                            flush=True,
                        )
                        self._sync_job_to_pg(job_id)
                        self._queue.put(job_id)
                    else:
                        print(
                            f"[jobs] Job {job_id} failed ({_classify_error(exc)}): {str(exc)[:300]} — manual retry available until retention expires.",
                            flush=True,
                        )
                        # Keep S3/local input intact until file_retention_minutes expires so the user can click Retry!
                        # Only remove the temporary downloaded copy created for this S3 run.
                        if s3_input_key and src.name.startswith(f"s3_{job_id}_") and src.exists():
                            src.unlink(missing_ok=True)
                        self._update_job(
                            job_id,
                            status="failed",
                            stage="Failed",
                            error=str(exc),
                            error_code=_classify_error(exc),
                            clear_lease=True,
                        )
            finally:
                job_timer.cancel()
                hb_stop.set()
                self._cancel_events.pop(job_id, None)
                with self._state_lock:
                    self._worker_state[worker_id].update({"status": "idle", "current_job_id": None, "heartbeat_at": time.time()})

        with self._state_lock:
            self._worker_state[worker_id].update({"status": "stopped", "current_job_id": None})

    def cleanup_expired(self) -> int:
        now_ts = time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id FROM jobs
                WHERE expires_at <= ?
                  AND media_purged = 0
                  AND status NOT IN ('queued', 'processing')
                """,
                (now_ts,),
            ).fetchall()
        purged = 0
        for row in rows:
            if self.purge_job_media(row["id"]):
                purged += 1

        with self._lock:
            all_rows = self._conn.execute(
                "SELECT id, output_dir, storage_backend FROM jobs WHERE media_purged = 0 AND status NOT IN ('queued', 'processing')"
            ).fetchall()
            now_iso = utc_now_iso()
            for r in all_rows:
                if (r["storage_backend"] or "local") == "local" and not Path(r["output_dir"]).exists():
                    self._conn.execute(
                        "UPDATE jobs SET media_purged = 1, media_purged_at = ? WHERE id = ?",
                        (now_iso, r["id"]),
                    )
            self._conn.commit()
        return purged

    def _requeue_due_retries(self) -> None:
        now_ts = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE status = 'queued' AND next_retry_at IS NOT NULL AND next_retry_at <= ?",
                (now_ts,),
            ).fetchall()
        for r in rows:
            self._queue.put(r["id"])

    def _maintenance_loop(self) -> None:
        while not self._stop_event.wait(30):
            try:
                self.reap_stale_jobs()
                self._requeue_due_retries()
                self.flush_outbox()
                self.cleanup_expired()
                self.cache.prune()
            except Exception:
                pass
