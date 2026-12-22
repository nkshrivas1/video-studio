"""
Lightweight SQLite job store + single-worker background queue.
Zero external broker (no Redis/Celery) to keep EC2 memory & cost minimal.
"""

from __future__ import annotations

import json
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from auth import AuthManager
from pg_store import PostgresStore
from processor import ProcessOptions, process_video_job


def estimate_token_cost_usd(provider: str, model: str, tokens: int) -> float:
    """Blended low-tier transcript-only token cost estimate in USD."""
    if not tokens or tokens <= 0:
        return 0.0
    prov = (provider or "").lower()
    mod = (model or "").lower()
    # Approximate blended input+output rate per 1M tokens
    if prov == "openai" or "gpt-4o-mini" in mod:
        rate_per_million = 0.30
    elif prov == "gemini" or "gemini" in mod:
        rate_per_million = 0.30 if "lite" not in mod else 0.10
    else:
        return 0.0
    return round((tokens / 1_000_000.0) * rate_per_million, 6)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    def __init__(
        self,
        data_dir: Path,
        file_retention_minutes: int = 15,
    ) -> None:
        self.data_dir = data_dir
        self.uploads_dir = data_dir / "uploads"
        self.outputs_dir = data_dir / "outputs"
        self.styles_ref_dir = data_dir / "style_refs"
        self.db_path = data_dir / "jobs.db"
        # Media files auto-delete quickly; SQLite metadata stays until user explicitly deletes
        self.file_retention_minutes = max(1, int(file_retention_minutes))

        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.styles_ref_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_db()
        self.pg = PostgresStore()
        self.auth = AuthManager(self._conn, self._lock, pg_store=self.pg)
        self._backfill_job_analytics()
        self._sync_all_to_postgres()

        self._queue: queue.Queue[str | None] = queue.Queue()
        self._ephemeral_ai_keys: dict[str, str] = {}
        self._stop_event = threading.Event()
        self._worker = threading.Thread(target=self._worker_loop, name="video-worker", daemon=True)
        self._cleaner = threading.Thread(target=self._cleanup_loop, name="cleanup-worker", daemon=True)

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
            # Backwards-compatible analytics & user-ownership columns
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
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def}")
            # Recover gracefully if server restarted mid-job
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
                UPDATE jobs
                SET status = 'failed',
                    stage = 'Interrupted by restart',
                    error = 'Server restarted while this job was queued or processing.',
                    updated_at = ?
                WHERE status IN ('queued', 'processing')
                """,
                (utc_now_iso(),),
            )
            self._conn.commit()

    def start(self) -> None:
        self.cleanup_expired()
        self._worker.start()
        self._cleaner.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._queue.put(None)
        self._worker.join(timeout=3)

    def _backfill_job_analytics(self) -> None:
        """Assign legacy jobs to the initial admin and extract per-video analytics from result_json."""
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
                uemail = admin_email if not r["user_id"] else None
                if uemail is not None:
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
                            uid, uemail, prov, model, tokens, cost, src_dur, out_dur,
                            elapsed, out_mb, retakes, sil,
                            opts.get("mode", "auto_edit"), opts.get("output_format", "16:9"), r["id"],
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE jobs SET
                            ai_provider = ?, ai_model = ?, ai_tokens_used = ?, estimated_cost_usd = ?,
                            source_duration_sec = ?, edited_duration_sec = ?, elapsed_sec = ?,
                            output_size_mb = ?, retakes_removed = ?, silence_removed_sec = ?,
                            mode = ?, output_format = ?
                        WHERE id = ? AND (source_duration_sec = 0 OR ai_tokens_used != ?)
                        """,
                        (
                            prov, model, tokens, cost, src_dur, out_dur, elapsed, out_mb,
                            retakes, sil, opts.get("mode", "auto_edit"), opts.get("output_format", "16:9"),
                            r["id"], tokens,
                        ),
                    )
            self._conn.commit()

    def _sync_job_to_pg(self, job_id: str) -> None:
        if not self.pg or not self.pg.enabled:
            return
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row:
            self.pg.upsert_job(dict(row))

    def _sync_all_to_postgres(self) -> None:
        if not self.pg or not self.pg.enabled:
            return
        u_cnt = self.auth.sync_all_to_pg()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs").fetchall()
            style_rows = self._conn.execute("SELECT * FROM user_styles").fetchall()
        j_cnt = 0
        for r in rows:
            if self.pg.upsert_job(dict(r)):
                j_cnt += 1
        s_cnt = 0
        for sr in style_rows:
            if self.pg.upsert_style(dict(sr)):
                s_cnt += 1
        print(f"[pg_store] Synced {u_cnt} user(s), {j_cnt} job(s), and {s_cnt} custom style(s) to PostgreSQL.")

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
        if self.pg and self.pg.enabled:
            self.pg.upsert_style(row)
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
        if self.pg and self.pg.enabled:
            self.pg.delete_style(style_id)
        return True

    def create_job(
        self,
        original_name: str,
        source_path: Path,
        options: ProcessOptions,
        ai_api_key: str = "",
        user: dict | None = None,
    ) -> dict:
        job_id = uuid.uuid4().hex[:12]
        out_dir = self.outputs_dir / job_id
        out_dir.mkdir(parents=True, exist_ok=True)
        now = utc_now_iso()
        expires_at = time.time() + self.file_retention_minutes * 60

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
        }

        uid = (user or {}).get("id", "")
        uemail = (user or {}).get("email", "")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    id, original_name, source_path, output_dir, options_json,
                    status, progress, stage, ai_credits_used, created_at, updated_at, expires_at,
                    user_id, user_email, ai_provider, mode, output_format
                ) VALUES (?, ?, ?, ?, ?, 'queued', 0, 'Queued', 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    original_name,
                    str(source_path),
                    str(out_dir),
                    json.dumps(options_dict),
                    now,
                    now,
                    expires_at,
                    uid,
                    uemail,
                    options.ai_provider if options.ai_provider != "off" else "local",
                    options.mode,
                    options.output_format,
                ),
            )
            self._conn.commit()

        if ai_api_key:
            # Keep user API key ONLY in memory for this single run — never written to SQLite/disk!
            self._ephemeral_ai_keys[job_id] = ai_api_key
        self._sync_job_to_pg(job_id)
        self._queue.put(job_id)
        return self.get_job(job_id) or {}

    def _row_to_dict(self, row: sqlite3.Row) -> dict:
        result = json.loads(row["result_json"]) if row["result_json"] else None
        options = json.loads(row["options_json"]) if row["options_json"] else {}
        return {
            "id": row["id"],
            "original_name": row["original_name"],
            "options": options,
            "status": row["status"],
            "progress": row["progress"],
            "stage": row["stage"],
            "error": row["error"],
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
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def get_job_paths(self, job_id: str) -> tuple[Path, Path] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if not row:
            return None
        return Path(row["source_path"]), Path(row["output_dir"])

    def list_jobs(self, limit: int = 20, user_id: str | None = None) -> list[dict]:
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
        return [self._row_to_dict(r) for r in rows]

    def get_analytics(
        self,
        *,
        scope_user_id: str | None = None,
        filter_user_id: str | None = None,
        filter_provider: str | None = None,
        filter_status: str | None = None,
        limit: int = 200,
    ) -> dict:
        clauses: list[str] = []
        params: list = []
        effective_user = scope_user_id or filter_user_id
        if effective_user:
            clauses.append("user_id = ?")
            params.append(effective_user)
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
            if tokens > 0 or prov in ("gemini", "openai"):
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
        """Delete ONLY video/zip/upload files from disk, keeping all metadata in SQLite."""
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row:
                return False
            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            now = utc_now_iso()
            self._conn.execute(
                "UPDATE jobs SET media_purged = 1, media_purged_at = ?, updated_at = ? WHERE id = ?",
                (now, now, job_id),
            )
            self._conn.commit()

        if src.exists():
            src.unlink(missing_ok=True)
        if src.parent != self.uploads_dir and src.parent.exists():
            shutil.rmtree(src.parent, ignore_errors=True)
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        self._sync_job_to_pg(job_id)
        return True

    def delete_job(self, job_id: str) -> bool:
        """Permanently delete both files on disk AND the metadata row in SQLite."""
        with self._lock:
            row = self._conn.execute(
                "SELECT source_path, output_dir FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row:
                return False
            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            self._conn.commit()

        if src.exists():
            src.unlink(missing_ok=True)
        if src.parent != self.uploads_dir and src.parent.exists():
            shutil.rmtree(src.parent, ignore_errors=True)
        if out_dir.exists():
            shutil.rmtree(out_dir, ignore_errors=True)
        if self.pg and self.pg.enabled:
            self.pg.delete_job(job_id)
        return True

    def _update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        progress: float | None = None,
        stage: str | None = None,
        error: str | None = None,
        result: dict | None = None,
        ai_credits_used: int | None = None,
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
        values.append(job_id)

        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?", values)
            self._conn.commit()
        if status in ("completed", "failed"):
            self._sync_job_to_pg(job_id)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id is None:
                break

            with self._lock:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                continue

            src = Path(row["source_path"])
            out_dir = Path(row["output_dir"])
            orig_name = str(row["original_name"])
            opts_data = json.loads(row["options_json"])
            options = ProcessOptions(**opts_data)

            self._update_job(job_id, status="processing", progress=1, stage="Starting FFmpeg")

            def _on_progress(pct: float, stage: str, _jid: str = job_id) -> None:
                self._update_job(_jid, progress=pct, stage=stage)

            try:
                ephemeral_key = self._ephemeral_ai_keys.pop(job_id, "")
                # Resolve user-saved custom style dict right before rendering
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
                )
                es = result.get("edit_summary") or {}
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
                    analytics=analytics_payload,
                )
                # Remove raw source upload immediately after rendering to save EBS disk on EC2
                if src.exists():
                    src.unlink(missing_ok=True)
            except Exception as exc:
                self._ephemeral_ai_keys.pop(job_id, None)
                self._update_job(
                    job_id,
                    status="failed",
                    stage="Failed",
                    error=str(exc),
                )
                if src.exists():
                    src.unlink(missing_ok=True)

    def cleanup_expired(self) -> int:
        """
        Auto-delete video media files past file_retention_minutes (and stray uploads),
        while preserving ALL job & credit metadata rows until the user deletes them.
        """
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

        # Also check for any completed/failed job whose output folder was already removed externally
        with self._lock:
            all_rows = self._conn.execute(
                "SELECT id, output_dir FROM jobs WHERE media_purged = 0 AND status NOT IN ('queued', 'processing')"
            ).fetchall()
            now_iso = utc_now_iso()
            for r in all_rows:
                if not Path(r["output_dir"]).exists():
                    self._conn.execute(
                        "UPDATE jobs SET media_purged = 1, media_purged_at = ? WHERE id = ?",
                        (now_iso, r["id"]),
                    )
            self._conn.commit()
        return purged

    def _cleanup_loop(self) -> None:
        while not self._stop_event.wait(60):
            try:
                self.cleanup_expired()
            except Exception:
                pass
