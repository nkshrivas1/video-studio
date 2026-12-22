"""
Content-addressed scene, thumbnail, and asset cache manager for Video Studio.

Tracks exact dependency hashes (scene JSON, theme, resolution, fps, quality tier,
renderer backend, schema version) in SQLite (and PostgreSQL when enabled) so:
- Unchanged scenes are NEVER re-rendered.
- Low-quality preview renders stay strictly separated from final exports.
- Editing one scene invalidates ONLY that scene's cache entry.
- LRU disk cap (CACHE_MAX_MB) keeps cheap EC2 EBS storage bounded.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

QUALITY_PROFILES: dict[str, dict[str, Any]] = {
    "preview": {
        "label": "Fast Preview",
        "max_width": 640,
        "max_height": 360,
        "fps": 15.0,
        "preset": "ultrafast",
        "crf": "30",
        "audio_bitrate": "96k",
    },
    "final": {
        "label": "Final Export",
        "max_width": 1920,
        "max_height": 1920,
        "fps": 30.0,
        "preset": "veryfast",
        "crf": "21",
        "audio_bitrate": "192k",
    },
}


def resolve_profile_dimensions(width: int, height: int, quality_tier: str) -> tuple[int, int, float]:
    prof = QUALITY_PROFILES.get(quality_tier, QUALITY_PROFILES["final"])
    if quality_tier == "preview":
        scale = min(prof["max_width"] / max(1, width), prof["max_height"] / max(1, height), 1.0)
        if height > width:
            scale = min(prof["max_height"] / max(1, width), prof["max_width"] / max(1, height), 1.0)
            # Portrait preview keeps ~360px wide
            scale = min(360 / max(1, width), 640 / max(1, height), 1.0)
        pw = max(160, int(round(width * scale / 2) * 2))
        ph = max(160, int(round(height * scale / 2) * 2))
        return pw, ph, float(prof["fps"])
    fw = max(160, int(round(width / 2) * 2))
    fh = max(160, int(round(height / 2) * 2))
    return fw, fh, float(prof["fps"])


class RenderCacheManager:
    def __init__(
        self,
        cache_dir: Path,
        conn: sqlite3.Connection,
        lock: threading.Lock,
        max_mb: int | None = None,
        pg_store=None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.scenes_dir = self.cache_dir / "scenes"
        self.thumbnails_dir = self.cache_dir / "thumbnails"
        self.assets_dir = self.cache_dir / "assets"
        self.scenes_dir.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)

        self._conn = conn
        self._lock = lock
        self._pg = pg_store
        env_cap = os.environ.get("CACHE_MAX_MB", "512").strip()
        self.max_mb = max(32, int(max_mb if max_mb is not None else (env_cap or 512)))
        self._hits = 0
        self._misses = 0
        self._init_table()

    def _init_table(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS render_cache (
                    cache_key TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    scene_id TEXT NOT NULL DEFAULT '',
                    composition_id TEXT NOT NULL DEFAULT '',
                    renderer_backend TEXT NOT NULL DEFAULT 'pillow',
                    quality_tier TEXT NOT NULL DEFAULT 'final',
                    file_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    deps_json TEXT,
                    created_at REAL NOT NULL,
                    last_used_at REAL NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_render_cache_comp ON render_cache(composition_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_render_cache_lru ON render_cache(last_used_at ASC)")
            self._conn.commit()

    def _subdir(self, kind: str) -> Path:
        if kind == "thumbnail":
            return self.thumbnails_dir
        if kind == "asset":
            return self.assets_dir
        return self.scenes_dir

    def get(self, cache_key: str) -> Path | None:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT file_path FROM render_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if not row:
                self._misses += 1
                return None
            p = Path(row["file_path"])
            if not p.is_file():
                self._conn.execute("DELETE FROM render_cache WHERE cache_key = ?", (cache_key,))
                self._conn.commit()
                self._misses += 1
                return None
            self._conn.execute(
                "UPDATE render_cache SET last_used_at = ? WHERE cache_key = ?",
                (now, cache_key),
            )
            self._conn.commit()
        self._hits += 1
        return p

    def target_path(self, cache_key: str, *, kind: str = "scene", ext: str = ".mp4") -> Path:
        safe_ext = ext if ext.startswith(".") else f".{ext}"
        return self._subdir(kind) / f"{cache_key}{safe_ext}"

    def put(
        self,
        cache_key: str,
        file_path: Path,
        *,
        kind: str = "scene",
        scene_id: str = "",
        composition_id: str = "",
        renderer_backend: str = "pillow",
        quality_tier: str = "final",
        deps: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        p = Path(file_path)
        size_bytes = p.stat().st_size if p.is_file() else 0
        now = time.time()
        row = {
            "cache_key": cache_key,
            "kind": kind,
            "scene_id": scene_id,
            "composition_id": composition_id,
            "renderer_backend": renderer_backend,
            "quality_tier": quality_tier,
            "file_path": str(p),
            "size_bytes": size_bytes,
            "deps_json": json.dumps(deps or {}),
            "created_at": now,
            "last_used_at": now,
        }
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO render_cache (
                    cache_key, kind, scene_id, composition_id, renderer_backend,
                    quality_tier, file_path, size_bytes, deps_json, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    file_path = excluded.file_path,
                    size_bytes = excluded.size_bytes,
                    deps_json = excluded.deps_json,
                    last_used_at = excluded.last_used_at
                """,
                (
                    row["cache_key"], row["kind"], row["scene_id"], row["composition_id"],
                    row["renderer_backend"], row["quality_tier"], row["file_path"],
                    row["size_bytes"], row["deps_json"], row["created_at"], row["last_used_at"],
                ),
            )
            self._conn.commit()
        if self._pg and self._pg.enabled:
            self._pg.upsert_cache_entry(row)
        return row

    def invalidate_composition(self, composition_id: str, *, scene_id: str | None = None) -> int:
        with self._lock:
            if scene_id:
                rows = self._conn.execute(
                    "SELECT cache_key, file_path FROM render_cache WHERE composition_id = ? AND scene_id = ?",
                    (composition_id, scene_id),
                ).fetchall()
                self._conn.execute(
                    "DELETE FROM render_cache WHERE composition_id = ? AND scene_id = ?",
                    (composition_id, scene_id),
                )
            else:
                rows = self._conn.execute(
                    "SELECT cache_key, file_path FROM render_cache WHERE composition_id = ?",
                    (composition_id,),
                ).fetchall()
                self._conn.execute("DELETE FROM render_cache WHERE composition_id = ?", (composition_id,))
            self._conn.commit()
        removed = 0
        for r in rows:
            try:
                Path(r["file_path"]).unlink(missing_ok=True)
            except Exception:
                pass
            if self._pg and self._pg.enabled:
                self._pg.delete_cache_entry(r["cache_key"])
            removed += 1
        return removed

    def prune(self, max_mb: int | None = None) -> dict[str, Any]:
        cap_bytes = int((max_mb if max_mb is not None else self.max_mb) * 1024 * 1024)
        with self._lock:
            rows = self._conn.execute(
                "SELECT cache_key, file_path, size_bytes FROM render_cache ORDER BY last_used_at ASC"
            ).fetchall()
        total = sum(int(r["size_bytes"] or 0) for r in rows)
        evicted = 0
        freed = 0
        to_delete: list[str] = []
        for r in rows:
            p = Path(r["file_path"])
            if not p.is_file():
                to_delete.append(r["cache_key"])
                total -= int(r["size_bytes"] or 0)
                continue
            if total <= cap_bytes:
                break
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
            total -= int(r["size_bytes"] or 0)
            freed += int(r["size_bytes"] or 0)
            evicted += 1
            to_delete.append(r["cache_key"])
        if to_delete:
            with self._lock:
                for k in to_delete:
                    self._conn.execute("DELETE FROM render_cache WHERE cache_key = ?", (k,))
                self._conn.commit()
            if self._pg and self._pg.enabled:
                for k in to_delete:
                    self._pg.delete_cache_entry(k)
        return {
            "evicted": evicted,
            "freed_mb": round(freed / (1024 * 1024), 2),
            "remaining_mb": round(max(0, total) / (1024 * 1024), 2),
            "cap_mb": round(cap_bytes / (1024 * 1024), 1),
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind, quality_tier, COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS bytes FROM render_cache GROUP BY kind, quality_tier"
            ).fetchall()
        total_entries = 0
        total_bytes = 0
        breakdown: list[dict[str, Any]] = []
        for r in rows:
            c = int(r["cnt"] or 0)
            b = int(r["bytes"] or 0)
            total_entries += c
            total_bytes += b
            breakdown.append({
                "kind": r["kind"],
                "quality_tier": r["quality_tier"],
                "entries": c,
                "size_mb": round(b / (1024 * 1024), 2),
            })
        total_lookups = self._hits + self._misses
        hit_rate = round((self._hits / total_lookups) * 100.0, 1) if total_lookups else 0.0
        return {
            "entries": total_entries,
            "size_mb": round(total_bytes / (1024 * 1024), 2),
            "max_mb": self.max_mb,
            "session_hits": self._hits,
            "session_misses": self._misses,
            "hit_rate_pct": hit_rate,
            "breakdown": breakdown,
        }
