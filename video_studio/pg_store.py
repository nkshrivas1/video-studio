"""
Optional PostgreSQL mirror/persistence store for Video Studio.

When POSTGRES_URL (e.g. postgresql://postgres@127.0.0.1:5432/video_studio) is configured
and reachable, automatically creates tables and syncs:
- users (accounts, roles, last login)
- jobs (full video metadata, durations, cuts, retakes, AI provider/model/tokens/cost,
        media_purged status, transcript & beat table JSONB)

Never crashes the app if PostgreSQL is temporarily down — logs a clear status and
exposes connection health via /api/health and /api/analytics.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

DEFAULT_POSTGRES_URL = "postgresql://127.0.0.1:5432/video_studio"


class PostgresStore:
    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = (dsn if dsn is not None else os.environ.get("POSTGRES_URL", "")).strip()
        self.enabled = False
        self.last_error = ""
        self._lock = threading.Lock()
        self._psycopg = None
        if self.dsn:
            self._connect_and_init()

    def _connect_and_init(self) -> None:
        try:
            import psycopg
            self._psycopg = psycopg
            with psycopg.connect(self.dsn, autocommit=True, connect_timeout=4) as conn:
                with conn.cursor() as cur:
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
                    cur.execute(
                        "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT TRUE"
                    )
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
                            options_json JSONB,
                            result_json JSONB,
                            error TEXT,
                            created_at TIMESTAMPTZ NOT NULL,
                            updated_at TIMESTAMPTZ NOT NULL
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_user_id ON jobs(user_id)")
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
            self.enabled = True
            self.last_error = ""
            print("[pg_store] Connected to PostgreSQL and initialized schema.")
        except Exception as exc:
            self.enabled = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"[pg_store] PostgreSQL unavailable ({self.last_error}). Using SQLite fallback.")

    def status(self) -> dict[str, Any]:
        # Mask credentials if any
        safe_target = self.dsn
        if "@" in safe_target and "://" in safe_target:
            scheme, rest = safe_target.split("://", 1)
            _, hostpart = rest.rsplit("@", 1)
            safe_target = f"{scheme}://***@{hostpart}"
        return {
            "configured": bool(self.dsn),
            "connected": self.enabled,
            "target": safe_target if self.dsn else None,
            "error": self.last_error or None,
        }

    def _run(self, fn) -> bool:
        if not self.enabled or not self._psycopg:
            return False
        with self._lock:
            try:
                with self._psycopg.connect(self.dsn, autocommit=True, connect_timeout=4) as conn:
                    with conn.cursor() as cur:
                        fn(cur)
                return True
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                print(f"[pg_store] Sync failed: {self.last_error}")
                return False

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
        def _op(cur):
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        return self._run(_op)

    def upsert_job(self, row: dict) -> bool:
        opts = row.get("options_json")
        if isinstance(opts, str):
            opts_str = opts
        else:
            opts_str = json.dumps(opts) if opts is not None else None

        res = row.get("result_json")
        if isinstance(res, str):
            res_str = res
        else:
            res_str = json.dumps(res) if res is not None else None

        def _op(cur):
            cur.execute(
                """
                INSERT INTO jobs (
                    id, user_id, user_email, original_name, status, mode, output_format,
                    source_duration_sec, edited_duration_sec, silence_removed_sec, retakes_removed,
                    ai_provider, ai_model, ai_tokens_used, estimated_cost_usd,
                    elapsed_sec, output_size_mb, media_purged, media_purged_at,
                    options_json, result_json, error, created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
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
                    opts_str,
                    res_str,
                    row.get("error"),
                    row["created_at"],
                    row["updated_at"],
                ),
            )
        return self._run(_op)

    def delete_job(self, job_id: str) -> bool:
        def _op(cur):
            cur.execute("DELETE FROM jobs WHERE id = %s", (job_id,))
        return self._run(_op)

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
        def _op(cur):
            cur.execute("DELETE FROM user_styles WHERE id = %s", (style_id,))
        return self._run(_op)

    def count_rows(self) -> dict[str, int]:
        if not self.enabled or not self._psycopg:
            return {"users": 0, "jobs": 0}
        with self._lock:
            try:
                with self._psycopg.connect(self.dsn, autocommit=True, connect_timeout=4) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT COUNT(*) FROM users")
                        u_cnt = int(cur.fetchone()[0])
                        cur.execute("SELECT COUNT(*) FROM jobs")
                        j_cnt = int(cur.fetchone()[0])
                        return {"users": u_cnt, "jobs": j_cnt}
            except Exception:
                return {"users": 0, "jobs": 0}
