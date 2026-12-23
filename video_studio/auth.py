"""
Authentication, HMAC-hardened OTP verification, hashed session tokens,
and DB-backed brute-force rate limiting for Video Studio.

Uses Python stdlib scrypt + HMAC-SHA256 + SHA-256 session token hashes
(zero external crypto dependencies, ARM64-safe).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_hex, expected_hex = stored_hash.split("$", 2)
        if scheme != "scrypt" or not salt_hex or not expected_hex:
            return False
        candidate = hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(candidate, stored_hash)
    except Exception:
        return False


def hash_session_token(token: str) -> str:
    """Never persist raw bearer/session tokens in the database."""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def load_or_create_secret_key(secret_file: Path | None = None) -> bytes:
    """Load SECRET_KEY from environment or a persisted local 0600 file."""
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key.encode("utf-8")
    if secret_file is not None:
        try:
            if secret_file.is_file():
                raw = secret_file.read_text(encoding="utf-8").strip()
                if raw:
                    return raw.encode("utf-8")
            secret_file.parent.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_hex(32)
            secret_file.write_text(generated, encoding="utf-8")
            try:
                os.chmod(secret_file, 0o600)
            except Exception:
                pass
            return generated.encode("utf-8")
        except Exception:
            pass
    return secrets.token_bytes(32)


def redact_secret(text: str, secret: str) -> str:
    """Remove an API key or sensitive token from log/error strings."""
    out = str(text or "")
    tok = (secret or "").strip()
    if tok and len(tok) >= 6:
        out = out.replace(tok, "[REDACTED]")
    return out


class AuthManager:
    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.Lock,
        session_days: int = 7,
        pg_store=None,
        secret_file: Path | None = None,
        skip_seed: bool = False,
    ) -> None:
        self._conn = conn
        self._lock = lock
        self._pg = pg_store
        self._secret_key = load_or_create_secret_key(secret_file)
        self.session_ttl_sec = max(1, session_days) * 86400
        self._init_tables()
        if not skip_seed:
            self.ensure_default_admin()

    def _init_tables(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    email_verified INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_login_at TEXT
                )
                """
            )
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(users)").fetchall()}
            if "email_verified" not in cols:
                self._conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS otp_codes (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    consumed_at REAL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_otp_email_purpose ON otp_codes(email, purpose)")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rate_limits (
                    bucket_key TEXT NOT NULL,
                    hit_ts REAL NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_limits_key_ts ON rate_limits(bucket_key, hit_ts)")

            # Migrate legacy plaintext sessions(token, ...) -> hashed sessions(token_hash, ...)
            sess_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if sess_cols and "token_hash" not in sess_cols and "token" in sess_cols:
                legacy_rows = self._conn.execute("SELECT token, user_id, created_at, expires_at FROM sessions").fetchall()
                self._conn.execute(
                    """
                    CREATE TABLE sessions_v2 (
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                    )
                    """
                )
                for lr in legacy_rows:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO sessions_v2 (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                        (hash_session_token(lr["token"]), lr["user_id"], lr["created_at"], lr["expires_at"]),
                    )
                self._conn.execute("DROP TABLE sessions")
                self._conn.execute("ALTER TABLE sessions_v2 RENAME TO sessions")
            else:
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                    )
                    """
                )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)")
            self._conn.commit()

    def ensure_default_admin(self) -> None:
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count > 0:
            return
        admin_email = os.environ.get("ADMIN_EMAIL", "admin@videostudio.local").strip().lower()
        admin_password = os.environ.get("ADMIN_PASSWORD", "admin1234").strip()
        admin_name = os.environ.get("ADMIN_NAME", "Admin").strip() or "Admin"
        self.create_user(admin_email, admin_password, name=admin_name, role="admin")
        print(
            f"[auth] Seeded initial admin user: {admin_email} (set ADMIN_PASSWORD in .env for production)",
            flush=True,
        )

    # ── Persistent Rate Limiting ──────────────────────────────────────────────

    def check_rate_limit(self, bucket_key: str, *, max_hits: int = 8, window_sec: int = 300) -> tuple[bool, int]:
        """Returns (allowed, retry_after_seconds)."""
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            self._conn.execute("DELETE FROM rate_limits WHERE hit_ts < ?", (cutoff,))
            rows = self._conn.execute(
                "SELECT hit_ts FROM rate_limits WHERE bucket_key = ? AND hit_ts >= ? ORDER BY hit_ts ASC",
                (bucket_key, cutoff),
            ).fetchall()
            self._conn.commit()
        if len(rows) >= max_hits:
            oldest = float(rows[0]["hit_ts"])
            wait_sec = max(1, int(window_sec - (now - oldest)))
            return False, wait_sec
        return True, 0

    def record_rate_hit(self, bucket_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO rate_limits (bucket_key, hit_ts) VALUES (?, ?)",
                (bucket_key, time.time()),
            )
            self._conn.commit()

    def clear_rate_limit(self, bucket_key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM rate_limits WHERE bucket_key = ?", (bucket_key,))
            self._conn.commit()

    # ── Users ─────────────────────────────────────────────────────────────────

    def create_user(
        self,
        email: str,
        password: str,
        name: str = "",
        role: str = "user",
        min_password_len: int = 8,
        email_verified: bool = True,
    ) -> dict:
        clean_email = (email or "").strip().lower()
        if not clean_email or not EMAIL_RE.match(clean_email) or len(clean_email) > 160:
            raise ValueError("Please enter a valid email address.")
        if not password or len(password) < min_password_len:
            raise ValueError(f"Password must be at least {min_password_len} characters long.")
        if role not in ("admin", "user"):
            role = "user"
        clean_name = (name or clean_email.split("@")[0]).strip()[:80]
        uid = uuid.uuid4().hex[:12]
        now = utc_now_iso()
        pw_hash = hash_password(password)
        verified_int = 1 if email_verified else 0
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO users (id, email, name, password_hash, role, email_verified, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uid, clean_email, clean_name, pw_hash, role, verified_int, now),
                )
                self._conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ValueError("An account with this email already exists.") from exc
        if self._pg and self._pg.enabled:
            self._pg.upsert_user({
                "id": uid,
                "email": clean_email,
                "name": clean_name,
                "password_hash": pw_hash,
                "role": role,
                "email_verified": email_verified,
                "created_at": now,
                "last_login_at": None,
            })
        return self.get_user_by_id(uid) or {}

    def get_user_by_id(self, user_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, email, name, role, email_verified, created_at, last_login_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["email_verified"] = bool(d.get("email_verified", 1))
        return d

    def get_user_by_email(self, email: str) -> dict | None:
        clean_email = (email or "").strip().lower()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, email, name, role, email_verified, created_at, last_login_at FROM users WHERE email = ?",
                (clean_email,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["email_verified"] = bool(d.get("email_verified", 1))
        return d

    def get_first_admin(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, email, name, role, email_verified, created_at, last_login_at FROM users WHERE role = 'admin' ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["email_verified"] = bool(d.get("email_verified", 1))
        return d

    def authenticate(self, email: str, password: str) -> dict | None:
        clean_email = (email or "").strip().lower()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, email, name, password_hash, role, email_verified, created_at, last_login_at FROM users WHERE email = ?",
                (clean_email,),
            ).fetchone()
        if not row or not verify_password(password or "", row["password_hash"]):
            return None
        verified = bool(row["email_verified"])
        if not verified:
            return {
                "id": row["id"],
                "email": row["email"],
                "name": row["name"],
                "role": row["role"],
                "email_verified": False,
                "created_at": row["created_at"],
                "last_login_at": row["last_login_at"],
            }
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
            self._conn.commit()
        if self._pg and self._pg.enabled:
            self._pg.upsert_user({
                "id": row["id"],
                "email": row["email"],
                "name": row["name"],
                "password_hash": row["password_hash"],
                "role": row["role"],
                "email_verified": True,
                "created_at": row["created_at"],
                "last_login_at": now,
            })
        return {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "role": row["role"],
            "email_verified": True,
            "created_at": row["created_at"],
            "last_login_at": now,
        }

    # ── 6-Digit OTP Verification & Password Reset (HMAC-SHA256 peppered) ─────

    def _hash_otp(self, email: str, purpose: str, code: str) -> str:
        payload = f"{email.strip().lower()}:{purpose}:{code.strip()}".encode("utf-8")
        return hmac.new(self._secret_key, payload, hashlib.sha256).hexdigest()

    def issue_otp(
        self,
        email: str,
        purpose: str = "verify",
        expire_minutes: int = 10,
        cooldown_sec: int = 30,
    ) -> tuple[str, dict]:
        """Generate & store an HMAC-hashed 6-digit OTP for an existing user. Enforces resend cooldown."""
        clean_email = (email or "").strip().lower()
        with self._lock:
            user = self._conn.execute(
                "SELECT id, email, name, role, email_verified FROM users WHERE email = ?",
                (clean_email,),
            ).fetchone()
            if not user:
                raise ValueError("No account found with this email.")
            now_ts = time.time()
            recent = self._conn.execute(
                """
                SELECT created_at FROM otp_codes
                WHERE email = ? AND purpose = ? AND consumed_at IS NULL
                ORDER BY created_at DESC LIMIT 1
                """,
                (clean_email, purpose),
            ).fetchone()
            if recent and (now_ts - float(recent["created_at"])) < cooldown_sec:
                wait_s = max(1, int(cooldown_sec - (now_ts - float(recent["created_at"]))))
                raise RuntimeError(f"Please wait {wait_s}s before requesting a new code.")

            self._conn.execute(
                "UPDATE otp_codes SET consumed_at = ? WHERE email = ? AND purpose = ? AND consumed_at IS NULL",
                (now_ts, clean_email, purpose),
            )
            code = f"{secrets.randbelow(1_000_000):06d}"
            code_hash = self._hash_otp(clean_email, purpose, code)
            otp_id = uuid.uuid4().hex[:12]
            expires_at = now_ts + expire_minutes * 60
            self._conn.execute(
                """
                INSERT INTO otp_codes (id, user_id, email, purpose, code_hash, attempts, max_attempts, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, 0, 5, ?, ?)
                """,
                (otp_id, user["id"], clean_email, purpose, code_hash, expires_at, now_ts),
            )
            self._conn.commit()
        return code, dict(user)

    def verify_otp(self, email: str, code: str, purpose: str = "verify") -> dict:
        """Verify HMAC-hashed 6-digit OTP, enforce expiry & attempt cap."""
        clean_email = (email or "").strip().lower()
        clean_code = re.sub(r"\D+", "", code or "")
        if len(clean_code) != 6:
            raise ValueError("Enter the 6-digit verification code.")

        now_ts = time.time()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM otp_codes
                WHERE email = ? AND purpose = ? AND consumed_at IS NULL
                ORDER BY created_at DESC LIMIT 1
                """,
                (clean_email, purpose),
            ).fetchone()
            if not row:
                raise ValueError("No active verification code found. Please request a new one.")
            if float(row["expires_at"]) <= now_ts:
                self._conn.execute("UPDATE otp_codes SET consumed_at = ? WHERE id = ?", (now_ts, row["id"]))
                self._conn.commit()
                raise ValueError("Verification code expired. Please request a new one.")
            if int(row["attempts"]) >= int(row["max_attempts"]):
                self._conn.execute("UPDATE otp_codes SET consumed_at = ? WHERE id = ?", (now_ts, row["id"]))
                self._conn.commit()
                raise ValueError("Too many wrong attempts. Please request a new code.")

            expected = row["code_hash"]
            candidate = self._hash_otp(clean_email, purpose, clean_code)
            if not hmac.compare_digest(candidate, expected):
                new_attempts = int(row["attempts"]) + 1
                self._conn.execute("UPDATE otp_codes SET attempts = ? WHERE id = ?", (new_attempts, row["id"]))
                self._conn.commit()
                left = max(0, int(row["max_attempts"]) - new_attempts)
                raise ValueError(
                    f"Incorrect code. {left} attempt(s) remaining." if left else "Too many wrong attempts. Request a new code."
                )

            self._conn.execute("UPDATE otp_codes SET consumed_at = ? WHERE id = ?", (now_ts, row["id"]))
            if purpose == "verify":
                now_iso = utc_now_iso()
                self._conn.execute(
                    "UPDATE users SET email_verified = 1, last_login_at = ? WHERE id = ?",
                    (now_iso, row["user_id"]),
                )
            self._conn.commit()
            user_row = self._conn.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()

        if not user_row:
            raise ValueError("Account no longer exists.")
        if self._pg and self._pg.enabled:
            ud = dict(user_row)
            ud["email_verified"] = bool(ud.get("email_verified", 1))
            self._pg.upsert_user(ud)
        return self.get_user_by_id(user_row["id"]) or {}

    def update_password(self, user_id: str, new_password: str, min_password_len: int = 8) -> dict:
        if not new_password or len(new_password) < min_password_len:
            raise ValueError(f"Password must be at least {min_password_len} characters long.")
        pw_hash = hash_password(new_password)
        now_iso = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE users SET password_hash = ?, email_verified = 1, last_login_at = ? WHERE id = ?",
                (pw_hash, now_iso, user_id),
            )
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._conn.commit()
            user_row = self._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user_row and self._pg and self._pg.enabled:
            ud = dict(user_row)
            ud["email_verified"] = True
            self._pg.upsert_user(ud)
            self._pg.delete_user_sessions(user_id)
        return self.get_user_by_id(user_id) or {}

    # ── Hashed Sessions ───────────────────────────────────────────────────────

    def create_session(self, user_id: str, ttl_seconds: int | None = None) -> str:
        raw_token = secrets.token_urlsafe(32)
        tok_hash = hash_session_token(raw_token)
        now = utc_now_iso()
        ttl = int(ttl_seconds) if ttl_seconds and ttl_seconds > 0 else self.session_ttl_sec
        expires = time.time() + ttl
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (time.time(),))
            self._conn.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (tok_hash, user_id, now, expires),
            )
            self._conn.commit()
        if self._pg and self._pg.enabled:
            self._pg.upsert_session(tok_hash, user_id, now, expires)
        return raw_token

    def get_user_from_session(self, token: str | None) -> dict | None:
        if not token:
            return None
        tok_hash = hash_session_token(token)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT u.id, u.email, u.name, u.role, u.email_verified, u.created_at, u.last_login_at, s.expires_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (tok_hash,),
            ).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) <= time.time():
            self.delete_session(token)
            return None
        return {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "role": row["role"],
            "email_verified": bool(row["email_verified"]),
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
        }

    def delete_session(self, token: str | None) -> None:
        if not token:
            return
        tok_hash = hash_session_token(token)
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (tok_hash,))
            self._conn.commit()
        if self._pg and self._pg.enabled:
            self._pg.delete_session(tok_hash)

    def list_users_with_stats(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    u.id, u.email, u.name, u.role, u.email_verified, u.created_at, u.last_login_at,
                    COUNT(j.id) AS total_videos,
                    SUM(CASE WHEN j.status = 'completed' THEN 1 ELSE 0 END) AS completed_videos,
                    COALESCE(SUM(j.ai_tokens_used), 0) AS total_tokens,
                    COALESCE(SUM(j.estimated_cost_usd), 0.0) AS total_cost_usd,
                    COALESCE(SUM(j.silence_removed_sec), 0.0) AS total_silence_saved_sec,
                    COALESCE(SUM(j.retakes_removed), 0) AS total_retakes_removed
                FROM users u
                LEFT JOIN jobs j ON j.user_id = u.id
                GROUP BY u.id
                ORDER BY total_tokens DESC, total_videos DESC, u.created_at ASC
                """
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["email_verified"] = bool(d.get("email_verified", 1))
            d["total_cost_usd"] = round(float(d.get("total_cost_usd") or 0.0), 6)
            d["total_silence_saved_sec"] = round(float(d.get("total_silence_saved_sec") or 0.0), 1)
            out.append(d)
        return out

    def delete_user(self, user_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            cur = self._conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            self._conn.commit()
            deleted = cur.rowcount > 0
        if deleted and self._pg and self._pg.enabled:
            self._pg.delete_user(user_id)
        return deleted

    def sync_all_to_pg(self) -> int:
        if not self._pg or not self._pg.enabled:
            return 0
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users").fetchall()
            sess_rows = self._conn.execute(
                "SELECT token_hash, user_id, created_at, expires_at FROM sessions WHERE expires_at > ?",
                (time.time(),),
            ).fetchall()
        cnt = 0
        for r in rows:
            if self._pg.upsert_user(dict(r)):
                cnt += 1
        for sr in sess_rows:
            self._pg.upsert_session(sr["token_hash"], sr["user_id"], sr["created_at"], sr["expires_at"])
        return cnt
