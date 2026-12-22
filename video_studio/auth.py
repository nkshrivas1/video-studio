"""
Lightweight authentication & session management for Video Studio.
Uses Python stdlib scrypt + SQLite HttpOnly sessions (zero external deps, ARM64-safe).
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
        if scheme != "scrypt":
            return False
        candidate = hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(candidate, stored_hash)
    except Exception:
        return False


class AuthManager:
    def __init__(
        self,
        conn: sqlite3.Connection,
        lock: threading.Lock,
        session_days: int = 7,
        pg_store=None,
    ) -> None:
        self._conn = conn
        self._lock = lock
        self._pg = pg_store
        self.session_ttl_sec = max(1, session_days) * 86400
        self._init_tables()
        self._seed_default_admin()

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
            # Backwards-compatible migration for existing users tables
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
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            self._conn.commit()

    def _seed_default_admin(self) -> None:
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count > 0:
            return
        admin_email = os.environ.get("ADMIN_EMAIL", "admin@videostudio.local").strip().lower()
        admin_password = os.environ.get("ADMIN_PASSWORD", "admin1234").strip()
        admin_name = os.environ.get("ADMIN_NAME", "Admin").strip() or "Admin"
        self.create_user(admin_email, admin_password, name=admin_name, role="admin")
        print(f"[auth] Seeded initial admin user: {admin_email} (set ADMIN_PASSWORD in .env for production)")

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
        if self._pg:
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
        if self._pg:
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

    # ── 6-Digit OTP Verification & Password Reset ─────────────────────────────

    def _hash_otp(self, email: str, purpose: str, code: str) -> str:
        payload = f"{email.strip().lower()}:{purpose}:{code.strip()}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def issue_otp(
        self,
        email: str,
        purpose: str = "verify",
        expire_minutes: int = 10,
        cooldown_sec: int = 30,
    ) -> tuple[str, dict]:
        """Generate & store a hashed 6-digit OTP for an existing user. Enforces resend cooldown."""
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

            # Invalidate previous active OTPs for same email+purpose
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
        """Verify hashed 6-digit OTP, enforce expiry & attempt cap, and mark user verified when purpose='verify'."""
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
                raise ValueError(f"Incorrect code. {left} attempt(s) remaining." if left else "Too many wrong attempts. Request a new code.")

            # Mark OTP consumed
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
        if self._pg:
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
            # Revoke existing sessions on password reset
            self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._conn.commit()
            user_row = self._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if user_row and self._pg:
            ud = dict(user_row)
            ud["email_verified"] = True
            self._pg.upsert_user(ud)
        return self.get_user_by_id(user_id) or {}

    def create_session(self, user_id: str, ttl_seconds: int | None = None) -> str:
        token = secrets.token_urlsafe(32)
        now = utc_now_iso()
        ttl = int(ttl_seconds) if ttl_seconds and ttl_seconds > 0 else self.session_ttl_sec
        expires = time.time() + ttl
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (time.time(),))
            self._conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token, user_id, now, expires),
            )
            self._conn.commit()
        return token

    def get_user_from_session(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT u.id, u.email, u.name, u.role, u.created_at, u.last_login_at, s.expires_at
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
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
            "created_at": row["created_at"],
            "last_login_at": row["last_login_at"],
        }

    def delete_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            self._conn.commit()

    def list_users_with_stats(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    u.id, u.email, u.name, u.role, u.created_at, u.last_login_at,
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
        if deleted and self._pg:
            self._pg.delete_user(user_id)
        return deleted

    def sync_all_to_pg(self) -> int:
        if not self._pg or not self._pg.enabled:
            return 0
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users").fetchall()
        cnt = 0
        for r in rows:
            if self._pg.upsert_user(dict(r)):
                cnt += 1
        return cnt
