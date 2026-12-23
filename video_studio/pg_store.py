"""
PostgreSQL persistence store & production source-of-truth adapter for Video Studio.

When POSTGRES_URL (e.g. postgresql://postgres@127.0.0.1:5432/video_studio) is configured
and reachable, automatically creates & migrates the full schema:
- users (accounts, roles, verification, last login)
- sessions (SHA-256 hashed tokens only — never plaintext)
- otp_codes (HMAC-SHA256 hashed OTP codes)
- rate_limits (shared sliding-window auth brute-force protection)
- jobs (metadata, reliability/heartbeat/retry/lease fields, S3 keys, AI cost telemetry)
- user_styles (saved custom design presets)
- compositions (engine-independent scene JSON compositions)
- render_cache (content-addressed scene/thumbnail cache metadata)

Uses psycopg_pool when installed, or a thread-safe persistent connection with automatic
reconnect so requests never pay a fresh TCP connect handshake per operation.
Never crashes the app on startup in local dev if PostgreSQL is down — unless DB_BACKEND=postgres.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

DEFAULT_POSTGRES_URL = "postgresql://127.0.0.1:5432/video_studio"


def _mask_dsn(dsn: str) -> str:
    if "@" in dsn and "://" in dsn:
        scheme, rest = dsn.split("://", 1)
        _, hostpart = rest.rsplit("@", 1)
        return f"{scheme}://***@{hostpart}"
    return dsn


class PostgresStore:
    def __init__(self, dsn: str | None = None, backend_mode: str | None = None) -> None:
        self.dsn = (dsn if dsn is not None else os.environ.get("POSTGRES_URL", "")).strip()
        self.backend_mode = (backend_mode or os.environ.get("DB_BACKEND", "auto")).strip().lower()
        if self.backend_mode not in {"auto", "sqlite", "postgres"}:
            self.backend_mode = "auto"
        self.enabled = False
        self.last_error = ""
        self._lock = threading.Lock()
        self._psycopg = None
        self._pool = None
        self._conn = None
        if self.dsn and self.backend_mode != "sqlite":
            self._connect_and_init()
        elif self.backend_mode == "postgres" and not self.dsn:
            self.last_error = "DB_BACKEND=postgres requires POSTGRES_URL to be set."
            print(f"[pg_store] ERROR: {self.last_error}", flush=True)

    @property
    def is_source_of_truth(self) -> bool:
        """True when PostgreSQL is configured as the authoritative production store."""
        return self.enabled and self.backend_mode == "postgres"

    def _connect_and_init(self) -> None:
        try:
            import psycopg

            self._psycopg = psycopg
            try:
                from psycopg_pool import ConnectionPool

                self._pool = ConnectionPool(
                    self.dsn,
                    min_size=1,
                    max_size=max(2, int(os.environ.get("PG_POOL_SIZE", "6"))),
                    timeout=5.0,
                    kwargs={"autocommit": True, "connect_timeout": 4},
                )
            except Exception:
                self._pool = None

            self._with_cursor(self._init_schema)
            self.enabled = True
            self.last_error = ""
            pool_mode = "pooled" if self._pool else "reusable-conn"
            print(
                f"[pg_store] Connected to PostgreSQL ({pool_mode}, mode={self.backend_mode}) and initialized schema.",
                flush=True,
            )
        except Exception as exc:
            self.enabled = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[pg_store] PostgreSQL unavailable ({self.last_error}).", flush=True)
            if self.backend_mode == "postgres":
                raise RuntimeError(f"PostgreSQL required (DB_BACKEND=postgres) but unavailable: {self.last_error}") from exc

    def _get_direct_conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = self._psycopg.connect(self.dsn, autocommit=True, connect_timeout=4)
        return self._conn

    def _with_cursor(self, fn):
        if self._pool is not None:
            with self._pool.connection() as conn:
                with conn.cursor() as cur:
                    return fn(cur)
        with self._lock:
            try:
                conn = self._get_direct_conn()
                with conn.cursor() as cur:
                    return fn(cur)
            except Exception:
                # Attempt single clean reconnect on broken pipe / restart
                try:
                    if self._conn is not None:
                        self._conn.close()
                except Exception:
                    pass
                self._conn = None
                conn = self._get_direct_conn()
                with conn.cursor() as cur:
                    return fn(cur)

    def _init_schema(self, cur) -> None:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                email_verified BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL,
                last_login_at TIMESTAMPTZ
            )
            """
        )
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT TRUE")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TIMESTAMPTZ NOT NULL,
                expires_at DOUBLE PRECISION NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS otp_codes (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                email TEXT NOT NULL,
                purpose TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 5,
                expires_at DOUBLE PRECISION NOT NULL,
                created_at DOUBLE PRECISION NOT NULL,
                consumed_at DOUBLE PRECISION
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_otp_email_purpose ON otp_codes(email, purpose)")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS rate_limits (
                bucket_key TEXT NOT NULL,
                hit_ts DOUBLE PRECISION NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_rate_limits_key_ts ON rate_limits(bucket_key, hit_ts)")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                user_email TEXT NOT NULL DEFAULT '',
                original_name TEXT NOT NULL,
                status TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'auto_edit',
                output_format TEXT NOT NULL DEFAULT '16:9',
                source_duration_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
                edited_duration_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
                silence_removed_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
                retakes_removed INTEGER NOT NULL DEFAULT 0,
                ai_provider TEXT NOT NULL DEFAULT 'local',
                ai_model TEXT NOT NULL DEFAULT '',
                ai_tokens_used INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
                elapsed_sec DOUBLE PRECISION NOT NULL DEFAULT 0,
                output_size_mb DOUBLE PRECISION NOT NULL DEFAULT 0,
                media_purged BOOLEAN NOT NULL DEFAULT FALSE,
                media_purged_at TIMESTAMPTZ,
                s3_input_key TEXT NOT NULL DEFAULT '',
                s3_output_keys_json JSONB,
                storage_backend TEXT NOT NULL DEFAULT 'local',
                worker_id TEXT NOT NULL DEFAULT '',
                heartbeat_at DOUBLE PRECISION,
                lease_expires_at DOUBLE PRECISION,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_retries INTEGER NOT NULL DEFAULT 2,
                next_retry_at DOUBLE PRECISION,
                cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
                error_code TEXT NOT NULL DEFAULT '',
                composition_id TEXT NOT NULL DEFAULT '',
                options_json JSONB,
                result_json JSONB,
                error TEXT,
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        # Backwards-compatible column migrations for existing PostgreSQL deployments
        pg_migrations = [
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS s3_input_key TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS s3_output_keys_json JSONB",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS storage_backend TEXT NOT NULL DEFAULT 'local'",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS worker_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS heartbeat_at DOUBLE PRECISION",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lease_expires_at DOUBLE PRECISION",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS max_retries INTEGER NOT NULL DEFAULT 2",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS next_retry_at DOUBLE PRECISION",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS cancel_requested BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS error_code TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS composition_id TEXT NOT NULL DEFAULT ''",
        ]
        for stmt in pg_migrations:
            cur.execute(stmt)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_user_id ON jobs(user_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs(created_at DESC)")

        cur.execute(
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
                created_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_user_styles_uid ON user_styles(user_id)")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS compositions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                job_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                schema_version INTEGER NOT NULL DEFAULT 1,
                width INTEGER NOT NULL DEFAULT 1920,
                height INTEGER NOT NULL DEFAULT 1080,
                fps DOUBLE PRECISION NOT NULL DEFAULT 30.0,
                duration_sec DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                renderer_backend TEXT NOT NULL DEFAULT 'pillow',
                document_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_compositions_user_id ON compositions(user_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_compositions_job_id ON compositions(job_id)")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS render_cache (
                cache_key TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                scene_id TEXT NOT NULL DEFAULT '',
                composition_id TEXT NOT NULL DEFAULT '',
                renderer_backend TEXT NOT NULL DEFAULT 'pillow',
                quality_tier TEXT NOT NULL DEFAULT 'final',
                file_path TEXT NOT NULL,
                size_bytes BIGINT NOT NULL DEFAULT 0,
                deps_json JSONB,
                created_at DOUBLE PRECISION NOT NULL,
                last_used_at DOUBLE PRECISION NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_render_cache_comp ON render_cache(composition_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_render_cache_lru ON render_cache(last_used_at ASC)")

    def close(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
            except Exception:
                pass
            self._pool = None
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def status(self) -> dict[str, Any]:
        return {
            "configured": bool(self.dsn),
            "connected": self.enabled,
            "mode": self.backend_mode,
            "source_of_truth": "postgres" if self.is_source_of_truth else "sqlite",
            "pooled": self._pool is not None,
            "target": _mask_dsn(self.dsn) if self.dsn else None,
            "error": self.last_error or None,
        }

    def ping(self) -> bool:
        if not self.enabled or not self._psycopg:
            return False
        try:
            self._with_cursor(lambda cur: cur.execute("SELECT 1"))
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    def _run(self, fn) -> bool:
        if not self.enabled or not self._psycopg:
            return False
        try:
            self._with_cursor(fn)
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[pg_store] Sync failed: {self.last_error}", flush=True)
            return False

    # ── Users / Auth ──────────────────────────────────────────────────────────

    def upsert_user(self, row: dict) -> bool:
        def _op(cur):
            cur.execute(
                """
                INSERT INTO users (id, email, name, password_hash, role, email_verified, created_at, last_login_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    email = EXCLUDED.email,
                    name = EXCLUDED.name,
                    password_hash = EXCLUDED.password_hash,
                    role = EXCLUDED.role,
                    email_verified = EXCLUDED.email_verified,
                    last_login_at = EXCLUDED.last_login_at
                """,
                (
                    row["id"],
                    row["email"],
                    row.get("name", ""),
                    row.get("password_hash", ""),
                    row.get("role", "user"),
                    bool(row.get("email_verified", True)),
                    row["created_at"],
                    row.get("last_login_at") or None,
                ),
            )

        return self._run(_op)

    def delete_user(self, user_id: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM users WHERE id = %s", (user_id,)))

    def upsert_session(self, token_hash: str, user_id: str, created_at: str, expires_at: float) -> bool:
        def _op(cur):
            cur.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at, expires_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (token_hash) DO UPDATE SET expires_at = EXCLUDED.expires_at
                """,
                (token_hash, user_id, created_at, float(expires_at)),
            )

        return self._run(_op)

    def delete_session(self, token_hash: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,)))

    def delete_user_sessions(self, user_id: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,)))

    # ── Jobs ──────────────────────────────────────────────────────────────────

    def upsert_job(self, row: dict) -> bool:
        def _json_str(val):
            if val is None or val == "":
                return None
            return val if isinstance(val, str) else json.dumps(val)

        def _op(cur):
            cur.execute(
                """
                INSERT INTO jobs (
                    id, user_id, user_email, original_name, status, mode, output_format,
                    source_duration_sec, edited_duration_sec, silence_removed_sec, retakes_removed,
                    ai_provider, ai_model, ai_tokens_used, estimated_cost_usd,
                    elapsed_sec, output_size_mb, media_purged, media_purged_at,
                    s3_input_key, s3_output_keys_json, storage_backend,
                    worker_id, heartbeat_at, lease_expires_at, attempt_count, max_retries,
                    next_retry_at, cancel_requested, error_code, composition_id,
                    options_json, result_json, error, created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s::jsonb, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s, %s
                )
                ON CONFLICT (id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    user_email = EXCLUDED.user_email,
                    original_name = EXCLUDED.original_name,
                    status = EXCLUDED.status,
                    mode = EXCLUDED.mode,
                    output_format = EXCLUDED.output_format,
                    source_duration_sec = EXCLUDED.source_duration_sec,
                    edited_duration_sec = EXCLUDED.edited_duration_sec,
                    silence_removed_sec = EXCLUDED.silence_removed_sec,
                    retakes_removed = EXCLUDED.retakes_removed,
                    ai_provider = EXCLUDED.ai_provider,
                    ai_model = EXCLUDED.ai_model,
                    ai_tokens_used = EXCLUDED.ai_tokens_used,
                    estimated_cost_usd = EXCLUDED.estimated_cost_usd,
                    elapsed_sec = EXCLUDED.elapsed_sec,
                    output_size_mb = EXCLUDED.output_size_mb,
                    media_purged = EXCLUDED.media_purged,
                    media_purged_at = EXCLUDED.media_purged_at,
                    s3_input_key = EXCLUDED.s3_input_key,
                    s3_output_keys_json = EXCLUDED.s3_output_keys_json,
                    storage_backend = EXCLUDED.storage_backend,
                    worker_id = EXCLUDED.worker_id,
                    heartbeat_at = EXCLUDED.heartbeat_at,
                    lease_expires_at = EXCLUDED.lease_expires_at,
                    attempt_count = EXCLUDED.attempt_count,
                    max_retries = EXCLUDED.max_retries,
                    next_retry_at = EXCLUDED.next_retry_at,
                    cancel_requested = EXCLUDED.cancel_requested,
                    error_code = EXCLUDED.error_code,
                    composition_id = EXCLUDED.composition_id,
                    options_json = EXCLUDED.options_json,
                    result_json = EXCLUDED.result_json,
                    error = EXCLUDED.error,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    row["id"],
                    row.get("user_id") or "",
                    row.get("user_email") or "",
                    row["original_name"],
                    row["status"],
                    row.get("mode") or "auto_edit",
                    row.get("output_format") or "16:9",
                    float(row.get("source_duration_sec") or 0.0),
                    float(row.get("edited_duration_sec") or 0.0),
                    float(row.get("silence_removed_sec") or 0.0),
                    int(row.get("retakes_removed") or 0),
                    row.get("ai_provider") or "local",
                    row.get("ai_model") or "",
                    int(row.get("ai_tokens_used") or 0),
                    float(row.get("estimated_cost_usd") or 0.0),
                    float(row.get("elapsed_sec") or 0.0),
                    float(row.get("output_size_mb") or 0.0),
                    bool(row.get("media_purged")),
                    row.get("media_purged_at") or None,
                    row.get("s3_input_key") or "",
                    _json_str(row.get("s3_output_keys_json")),
                    row.get("storage_backend") or "local",
                    row.get("worker_id") or "",
                    row.get("heartbeat_at"),
                    row.get("lease_expires_at"),
                    int(row.get("attempt_count") or 0),
                    int(row.get("max_retries") if row.get("max_retries") is not None else 2),
                    row.get("next_retry_at"),
                    bool(row.get("cancel_requested")),
                    row.get("error_code") or "",
                    row.get("composition_id") or "",
                    _json_str(row.get("options_json")),
                    _json_str(row.get("result_json")),
                    row.get("error"),
                    row["created_at"],
                    row["updated_at"],
                ),
            )

        return self._run(_op)

    def delete_job(self, job_id: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM jobs WHERE id = %s", (job_id,)))

    def fetch_all_table(self, table: str) -> list[dict]:
        """Safe allowlisted table dump used to hydrate SQLite cache from PostgreSQL when PG is source of truth."""
        allowed = {"users", "sessions", "jobs", "user_styles", "compositions"}
        if table not in allowed or not self.enabled:
            return []
        try:
            def _op(cur):
                cur.execute(f"SELECT * FROM {table}")
                cols = [d.name for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]

            return self._with_cursor(_op) or []
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []

    # ── Styles ────────────────────────────────────────────────────────────────

    def upsert_style(self, row: dict) -> bool:
        def _op(cur):
            cur.execute(
                """
                INSERT INTO user_styles (
                    id, user_id, name, bg_color, card_color, ink_color, accent_color,
                    grid_style, card_style, style_prompt, ref_image_name, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    bg_color = EXCLUDED.bg_color,
                    card_color = EXCLUDED.card_color,
                    ink_color = EXCLUDED.ink_color,
                    accent_color = EXCLUDED.accent_color,
                    grid_style = EXCLUDED.grid_style,
                    card_style = EXCLUDED.card_style,
                    style_prompt = EXCLUDED.style_prompt,
                    ref_image_name = EXCLUDED.ref_image_name
                """,
                (
                    row["id"],
                    row["user_id"],
                    row["name"],
                    row["bg_color"],
                    row["card_color"],
                    row["ink_color"],
                    row["accent_color"],
                    row["grid_style"],
                    row["card_style"],
                    row.get("style_prompt", ""),
                    row.get("ref_image_name"),
                    row["created_at"],
                ),
            )

        return self._run(_op)

    def delete_style(self, style_id: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM user_styles WHERE id = %s", (style_id,)))

    # ── Compositions ──────────────────────────────────────────────────────────

    def upsert_composition(self, row: dict) -> bool:
        doc_val = row.get("document_json")
        doc_str = doc_val if isinstance(doc_val, str) else json.dumps(doc_val or {})

        def _op(cur):
            cur.execute(
                """
                INSERT INTO compositions (
                    id, user_id, job_id, title, schema_version, width, height,
                    fps, duration_sec, renderer_backend, document_json, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    schema_version = EXCLUDED.schema_version,
                    width = EXCLUDED.width,
                    height = EXCLUDED.height,
                    fps = EXCLUDED.fps,
                    duration_sec = EXCLUDED.duration_sec,
                    renderer_backend = EXCLUDED.renderer_backend,
                    document_json = EXCLUDED.document_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    row["id"],
                    row.get("user_id") or "",
                    row.get("job_id") or "",
                    row.get("title") or "Untitled Composition",
                    int(row.get("schema_version") or 1),
                    int(row.get("width") or 1920),
                    int(row.get("height") or 1080),
                    float(row.get("fps") or 30.0),
                    float(row.get("duration_sec") or 0.0),
                    row.get("renderer_backend") or "pillow",
                    doc_str,
                    row["created_at"],
                    row["updated_at"],
                ),
            )

        return self._run(_op)

    def delete_composition(self, comp_id: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM compositions WHERE id = %s", (comp_id,)))

    # ── Render Cache ──────────────────────────────────────────────────────────

    def upsert_cache_entry(self, row: dict) -> bool:
        deps_val = row.get("deps_json")
        deps_str = deps_val if isinstance(deps_val, str) else json.dumps(deps_val or {})

        def _op(cur):
            cur.execute(
                """
                INSERT INTO render_cache (
                    cache_key, kind, scene_id, composition_id, renderer_backend,
                    quality_tier, file_path, size_bytes, deps_json, created_at, last_used_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (cache_key) DO UPDATE SET
                    last_used_at = EXCLUDED.last_used_at,
                    size_bytes = EXCLUDED.size_bytes,
                    file_path = EXCLUDED.file_path
                """,
                (
                    row["cache_key"],
                    row["kind"],
                    row.get("scene_id") or "",
                    row.get("composition_id") or "",
                    row.get("renderer_backend") or "pillow",
                    row.get("quality_tier") or "final",
                    row["file_path"],
                    int(row.get("size_bytes") or 0),
                    deps_str,
                    float(row.get("created_at") or time.time()),
                    float(row.get("last_used_at") or time.time()),
                ),
            )

        return self._run(_op)

    def delete_cache_entry(self, cache_key: str) -> bool:
        return self._run(lambda cur: cur.execute("DELETE FROM render_cache WHERE cache_key = %s", (cache_key,)))

    def count_rows(self) -> dict[str, int]:
        if not self.enabled or not self._psycopg:
            return {"users": 0, "jobs": 0, "compositions": 0, "user_styles": 0}
        try:
            def _op(cur):
                out = {}
                for tbl in ("users", "jobs", "compositions", "user_styles"):
                    cur.execute(f"SELECT COUNT(*) FROM {tbl}")
                    out[tbl] = int(cur.fetchone()[0])
                return out

            return self._with_cursor(_op) or {"users": 0, "jobs": 0, "compositions": 0, "user_styles": 0}
        except Exception:
            return {"users": 0, "jobs": 0, "compositions": 0, "user_styles": 0}
