"""
Video Studio — Lightweight FastAPI web server.
Designed for minimal memory, disk, and AI credit usage on local or AWS EC2.
"""

from __future__ import annotations

import csv
import io
import os
import re
import secrets
import shutil
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from jobs import JobManager
from audio_director import available_server_ai_providers, test_ai_connection
from mailer import send_otp_email, smtp_config, test_smtp_connection
from motion_graphics import extract_palette_from_image, list_broll_categories, list_themes, resolve_styles_dir
from processor import (
    FORMAT_PRESETS,
    QUALITY_PRESETS,
    VIDEO_EXTS,
    ProcessOptions,
    check_ffmpeg,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data")))
STATIC_DIR = BASE_DIR / "static"
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "4096"))
MIN_FREE_DISK_GB = float(os.environ.get("MIN_FREE_DISK_GB", "2.0"))
FILE_RETENTION_MINUTES = int(os.environ.get("FILE_RETENTION_MINUTES", "15"))
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "").strip()
ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "true").strip().lower() in {"1", "true", "yes"}
SESSION_COOKIE = "vs_session"

# Lightweight in-memory brute-force protection for /api/auth/login
_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_RATE_WINDOW_SEC = 300
_RATE_MAX_FAILS = 8


def _rate_key(request: Request, email: str) -> str:
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "local")
    return f"{ip}:{(email or '').strip().lower()}"


def _check_login_rate_limit(key: str) -> None:
    now = time.time()
    hits = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < _RATE_WINDOW_SEC]
    _LOGIN_ATTEMPTS[key] = hits
    if len(hits) >= _RATE_MAX_FAILS:
        wait_min = max(1, int((_RATE_WINDOW_SEC - (now - hits[0])) // 60) + 1)
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in {wait_min} minute(s).",
        )


def _record_login_failure(key: str) -> None:
    now = time.time()
    hits = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < _RATE_WINDOW_SEC]
    hits.append(now)
    _LOGIN_ATTEMPTS[key] = hits

job_manager = JobManager(DATA_DIR, file_retention_minutes=FILE_RETENTION_MINUTES)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    job_manager.start()
    try:
        yield
    finally:
        job_manager.stop()


app = FastAPI(title="Video Studio", lifespan=lifespan)


def require_user(
    request: Request,
    x_access_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> dict:
    # 1. Cookie session auth (primary)
    cookie_tok = request.cookies.get(SESSION_COOKIE)
    user = job_manager.auth.get_user_from_session(cookie_tok)
    if user:
        return user
    # 2. Optional legacy X-Access-Token API bypass (maps to first admin)
    if ACCESS_TOKEN:
        provided = (x_access_token or token or "").strip()
        if provided and secrets.compare_digest(provided, ACCESS_TOKEN):
            admin = job_manager.auth.get_first_admin()
            if admin:
                return admin
    raise HTTPException(status_code=401, detail="Please sign in to continue.")


def require_admin(user: dict = Depends(require_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin privileges required.")
    return user


def _set_session_cookie(response: Response, request: Request, tok: str, max_age: int = 7 * 86400) -> None:
    is_https = request.headers.get("x-forwarded-proto", "").lower() == "https" or request.url.scheme == "https"
    response.set_cookie(
        key=SESSION_COOKIE,
        value=tok,
        httponly=True,
        samesite="lax",
        secure=is_https,
        max_age=max_age,
        path="/",
    )


def _safe_filename(raw_name: str) -> str:
    name = Path(raw_name or "video.mp4").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("_") or "video"
    ext = Path(name).suffix.lower() or ".mp4"
    return f"{stem}{ext}"


@app.get("/api/health")
def health() -> dict:
    ff = check_ffmpeg()
    return {
        "status": "ok" if ff["available"] else "missing_ffmpeg",
        "ffmpeg": ff,
        "max_upload_mb": MAX_UPLOAD_MB,
        "file_retention_minutes": FILE_RETENTION_MINUTES,
        "postgres": job_manager.pg.status(),
    }


@app.get("/api/config")
def config() -> dict:
    return {
        "formats": FORMAT_PRESETS,
        "qualities": QUALITY_PRESETS,
        "framing_modes": [
            {"id": "crop", "label": "Center Fill", "hint": "Crop edges to fill the frame"},
            {"id": "blur", "label": "Blur Background", "hint": "Keep entire video visible"},
            {"id": "pad", "label": "Clean Bars", "hint": "Fit inside solid frame"},
        ],
        "processing_modes": [
            {"id": "auto_edit", "label": "Smart Auto-Edit", "hint": "Cuts, zooms, graphics & SFX (0 AI credits)"},
            {"id": "auto_shorts", "label": "Auto Shorts", "hint": "Silence-aware cuts (0 AI credits)"},
            {"id": "convert_full", "label": "Convert Full", "hint": "Reframe entire video (0 AI credits)"},
            {"id": "custom_trim", "label": "Custom Ranges", "hint": "Exact timestamps (0 AI credits)"},
        ],
        "themes": list_themes(),
        "broll_categories": list_broll_categories(),
        "styles_assets_available": resolve_styles_dir() is not None,
        "server_ai_providers": available_server_ai_providers(),
        "max_upload_mb": MAX_UPLOAD_MB,
        "file_retention_minutes": FILE_RETENTION_MINUTES,
        "auth_required": True,
        "allow_signup": ALLOW_SIGNUP,
        "smtp_configured": smtp_config()["configured"],
        "ffmpeg": check_ffmpeg(),
    }


# ── Authentication Routes ──────────────────────────────────────────────────────

@app.post("/api/auth/login")
def api_login(
    request: Request,
    response: Response,
    email: str = Form(...),
    password: str = Form(...),
    remember_me: bool = Form(True),
):
    rkey = _rate_key(request, email)
    _check_login_rate_limit(rkey)
    user = job_manager.auth.authenticate(email, password)
    if not user:
        _record_login_failure(rkey)
        raise HTTPException(status_code=401, detail="Incorrect email or password.")
    _LOGIN_ATTEMPTS.pop(rkey, None)

    if not user.get("email_verified", True):
        mode = "smtp" if smtp_config()["configured"] else "console"
        try:
            code, _ = job_manager.auth.issue_otp(user["email"], purpose="verify")
            mail_res = send_otp_email(user["email"], code, purpose="verify")
            mode = mail_res.get("mode", mode)
        except RuntimeError:
            pass
        return JSONResponse(
            status_code=403,
            content={
                "detail": "Please verify your email address with the 6-digit code we sent.",
                "requires_verification": True,
                "email": user["email"],
                "delivery_mode": mode,
            },
        )

    ttl = (30 * 86400) if remember_me else 86400
    tok = job_manager.auth.create_session(user["id"], ttl_seconds=ttl)
    _set_session_cookie(response, request, tok, max_age=ttl)
    return {"user": user}


@app.post("/api/auth/register")
def api_register(
    email: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(""),
    name: str = Form(""),
) -> dict:
    if not ALLOW_SIGNUP:
        raise HTTPException(status_code=403, detail="Public sign-up is disabled on this server.")
    if confirm_password and password != confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    if not name.strip():
        raise HTTPException(status_code=400, detail="Please enter your full name.")

    existing = job_manager.auth.get_user_by_email(email)
    if existing and not existing.get("email_verified", True):
        # Allow completing verification on a previously unverified signup
        user = existing
    else:
        try:
            user = job_manager.auth.create_user(
                email, password, name=name, role="user",
                min_password_len=8, email_verified=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        code, _ = job_manager.auth.issue_otp(user["email"], purpose="verify")
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    mail_res = send_otp_email(user["email"], code, purpose="verify")
    if not mail_res["sent"]:
        raise HTTPException(status_code=502, detail=mail_res.get("error") or "Could not send verification email.")

    return {
        "requires_verification": True,
        "email": user["email"],
        "delivery_mode": mail_res["mode"],
        "message": (
            f"Verification code sent to {user['email']}."
            if mail_res["mode"] == "smtp"
            else "SMTP not configured yet — check the server console for the 6-digit test code."
        ),
    }


@app.post("/api/auth/verify-otp")
def api_verify_otp(
    request: Request,
    response: Response,
    email: str = Form(...),
    code: str = Form(...),
) -> dict:
    try:
        user = job_manager.auth.verify_otp(email, code, purpose="verify")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ttl = 7 * 86400
    tok = job_manager.auth.create_session(user["id"], ttl_seconds=ttl)
    _set_session_cookie(response, request, tok, max_age=ttl)
    return {"user": user}


@app.post("/api/auth/resend-otp")
def api_resend_otp(
    email: str = Form(...),
    purpose: str = Form("verify"),
) -> dict:
    clean_purpose = "reset" if purpose == "reset" else "verify"
    try:
        code, user = job_manager.auth.issue_otp(email, purpose=clean_purpose)
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except ValueError as exc:
        if clean_purpose == "reset":
            return {"ok": True, "delivery_mode": "smtp", "message": "If an account exists, a code has been sent."}
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    mail_res = send_otp_email(user["email"], code, purpose=clean_purpose)
    if not mail_res["sent"]:
        raise HTTPException(status_code=502, detail=mail_res.get("error") or "Could not send code.")
    return {
        "ok": True,
        "delivery_mode": mail_res["mode"],
        "message": (
            f"A new 6-digit code was sent to {user['email']}."
            if mail_res["mode"] == "smtp"
            else "SMTP not configured yet — check the server console for the new 6-digit test code."
        ),
    }


@app.post("/api/auth/forgot-password")
def api_forgot_password(email: str = Form(...)) -> dict:
    existing = job_manager.auth.get_user_by_email(email)
    mode = "smtp" if smtp_config()["configured"] else "console"
    if existing:
        try:
            code, _ = job_manager.auth.issue_otp(existing["email"], purpose="reset")
            mail_res = send_otp_email(existing["email"], code, purpose="reset")
            mode = mail_res.get("mode", mode)
            if not mail_res["sent"]:
                raise HTTPException(status_code=502, detail=mail_res.get("error") or "Could not send reset email.")
        except RuntimeError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
    return {
        "ok": True,
        "email": (email or "").strip().lower(),
        "delivery_mode": mode,
        "message": (
            "If an account exists with this email, a 6-digit reset code has been sent."
            if mode == "smtp"
            else "SMTP not configured yet — if the account exists, check the server console for the 6-digit code."
        ),
    }


@app.post("/api/auth/reset-password")
def api_reset_password(
    request: Request,
    response: Response,
    email: str = Form(...),
    code: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(""),
) -> dict:
    if confirm_password and new_password != confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    if len(new_password or "") < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
    try:
        user = job_manager.auth.verify_otp(email, code, purpose="reset")
        user = job_manager.auth.update_password(user["id"], new_password, min_password_len=8)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ttl = 7 * 86400
    tok = job_manager.auth.create_session(user["id"], ttl_seconds=ttl)
    _set_session_cookie(response, request, tok, max_age=ttl)
    return {"user": user}


@app.post("/api/admin/test-smtp")
def api_admin_test_smtp(
    to_email: str = Form(""),
    admin: dict = Depends(require_admin),
) -> dict:
    recipient = (to_email or admin["email"]).strip()
    return test_smtp_connection(recipient)


@app.post("/api/auth/logout")
def api_logout(request: Request, response: Response) -> dict:
    job_manager.auth.delete_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def api_me(user: dict = Depends(require_user)) -> dict:
    return {"user": user, "allow_signup": ALLOW_SIGNUP}


# ── Analytics & Admin User Routes ──────────────────────────────────────────────

@app.get("/api/analytics")
def api_analytics(
    user_id: str | None = Query(default=None),
    provider: str = Query(default="all"),
    status: str = Query(default="all"),
    user: dict = Depends(require_user),
) -> dict:
    is_admin = user.get("role") == "admin"
    data = job_manager.get_analytics(
        scope_user_id=None if is_admin else user["id"],
        filter_user_id=(user_id or None) if is_admin else None,
        filter_provider=provider,
        filter_status=status,
        limit=300,
    )
    data["current_user"] = user
    data["is_admin"] = is_admin
    data["postgres"] = job_manager.pg.status()
    if is_admin:
        data["users"] = job_manager.auth.list_users_with_stats()
    return data


@app.get("/api/analytics/export.csv")
def api_analytics_csv(
    user_id: str | None = Query(default=None),
    provider: str = Query(default="all"),
    status: str = Query(default="all"),
    user: dict = Depends(require_user),
):
    is_admin = user.get("role") == "admin"
    data = job_manager.get_analytics(
        scope_user_id=None if is_admin else user["id"],
        filter_user_id=(user_id or None) if is_admin else None,
        filter_provider=provider,
        filter_status=status,
        limit=1000,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Job ID", "Video", "User", "Status", "Mode", "Format",
        "Source Duration (s)", "Edited Duration (s)", "Silence Removed (s)",
        "Retakes Removed", "AI Provider", "AI Model", "AI Tokens/Credits",
        "Est. Cost (USD)", "Render Time (s)", "Output Size (MB)", "Created At",
    ])
    for v in data["videos"]:
        writer.writerow([
            v["id"], v["original_name"], v["user_email"], v["status"], v["mode"], v["output_format"],
            v["source_duration_sec"], v["edited_duration_sec"], v["silence_removed_sec"],
            v["retakes_removed"], v["ai_provider"], v["ai_model"], v["ai_tokens_used"],
            f"{v['estimated_cost_usd']:.6f}", v["elapsed_sec"], v["output_size_mb"], v["created_at"],
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="video_studio_credits_report.csv"'},
    )


@app.get("/api/admin/users")
def api_admin_list_users(_admin: dict = Depends(require_admin)) -> dict:
    return {"users": job_manager.auth.list_users_with_stats()}


@app.post("/api/admin/users")
def api_admin_create_user(
    email: str = Form(...),
    password: str = Form(...),
    name: str = Form(""),
    role: str = Form("user"),
    _admin: dict = Depends(require_admin),
) -> dict:
    try:
        created = job_manager.auth.create_user(email, password, name=name, role=role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": created}


@app.delete("/api/admin/users/{user_id}")
def api_admin_delete_user(user_id: str, admin: dict = Depends(require_admin)) -> dict:
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot delete your own admin account.")
    if not job_manager.auth.delete_user(user_id):
        raise HTTPException(status_code=404, detail="User not found.")
    return {"deleted": True, "id": user_id}


# ── User-Saved Custom Style Reference Routes ──────────────────────────────────

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_REF_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _validate_hex(value: str, fallback: str) -> str:
    clean = (value or "").strip()
    return clean.upper() if _HEX_COLOR_RE.match(clean) else fallback


@app.get("/api/styles")
def api_list_styles(user: dict = Depends(require_user)) -> dict:
    return {
        "builtin": list_themes(),
        "custom": job_manager.list_styles(user["id"]),
    }


@app.post("/api/styles/extract-palette")
async def api_extract_palette(
    ref_image: UploadFile = File(...),
    _user: dict = Depends(require_user),
) -> dict:
    ext = Path(ref_image.filename or "ref.png").suffix.lower()
    if ext not in _REF_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="Upload a PNG, JPG, or WebP reference image.")
    data = await ref_image.read(6 * 1024 * 1024)
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Reference image must be 5 MB or smaller.")
    tmp_path = job_manager.uploads_dir / f"pal_{uuid.uuid4().hex}{ext}"
    try:
        tmp_path.write_bytes(data)
        return extract_palette_from_image(tmp_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read image: {exc}") from exc
    finally:
        tmp_path.unlink(missing_ok=True)


@app.post("/api/styles")
async def api_create_style(
    name: str = Form(...),
    bg_color: str = Form("#F3F4F7"),
    card_color: str = Form("#FFFFFF"),
    ink_color: str = Form("#11151C"),
    accent_color: str = Form("#FF5500"),
    grid_style: str = Form("grid"),
    card_style: str = Form("elevated"),
    style_prompt: str = Form(""),
    ref_image: UploadFile | None = File(default=None),
    user: dict = Depends(require_user),
) -> dict:
    clean_name = (name or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Enter a name for your custom style.")

    style_id = f"custom_{uuid.uuid4().hex[:10]}"
    saved_ref_name: str | None = None
    if ref_image and ref_image.filename:
        ext = Path(ref_image.filename).suffix.lower()
        if ext not in _REF_IMAGE_EXTS:
            raise HTTPException(status_code=400, detail="Reference image must be PNG, JPG, or WebP.")
        raw = await ref_image.read(6 * 1024 * 1024)
        if len(raw) > 5 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Reference image must be 5 MB or smaller.")
        if raw:
            user_dir = job_manager.styles_ref_dir / user["id"]
            user_dir.mkdir(parents=True, exist_ok=True)
            saved_ref_name = f"{style_id}{ext}"
            (user_dir / saved_ref_name).write_bytes(raw)

    style_row = job_manager.create_style(
        user_id=user["id"],
        name=clean_name,
        bg_color=_validate_hex(bg_color, "#F3F4F7"),
        card_color=_validate_hex(card_color, "#FFFFFF"),
        ink_color=_validate_hex(ink_color, "#11151C"),
        accent_color=_validate_hex(accent_color, "#FF5500"),
        grid_style=grid_style,
        card_style=card_style,
        style_prompt=style_prompt,
        ref_image_name=saved_ref_name,
        style_id=style_id,
    )
    style_row["custom"] = True
    style_row["bg"] = style_row["bg_color"]
    style_row["card"] = style_row["card_color"]
    style_row["ink"] = style_row["ink_color"]
    style_row["accent"] = style_row["accent_color"]
    style_row["ref_image_url"] = f"/api/styles/{style_id}/ref" if saved_ref_name else None
    return {"style": style_row}


@app.get("/api/styles/{style_id}/ref")
def api_style_ref_image(style_id: str, user: dict = Depends(require_user)):
    st = job_manager.get_style(style_id, user_id=None if user.get("role") == "admin" else user["id"])
    if not st or not st.get("ref_image_name"):
        raise HTTPException(status_code=404, detail="Reference image not found.")
    img_path = job_manager.styles_ref_dir / st["user_id"] / Path(st["ref_image_name"]).name
    if not img_path.is_file():
        raise HTTPException(status_code=404, detail="Reference image missing.")
    return FileResponse(img_path)


@app.delete("/api/styles/{style_id}")
def api_delete_style(style_id: str, user: dict = Depends(require_user)) -> dict:
    if not job_manager.delete_style(style_id, user["id"], is_admin=(user.get("role") == "admin")):
        raise HTTPException(status_code=404, detail="Style not found.")
    return {"deleted": True, "id": style_id}


@app.post("/api/test-ai-key")
def api_test_ai_key(
    ai_provider: str = Form("gemini"),
    x_ai_api_key: str | None = Header(default=None),
    _user: dict = Depends(require_user),
) -> dict:
    return test_ai_connection(ai_provider, (x_ai_api_key or "").strip())


@app.post("/api/jobs")
async def create_job(
    file: UploadFile = File(...),
    output_format: str = Form("16:9"),
    framing: str = Form("crop"),
    mode: str = Form("auto_edit"),
    max_clips: int = Form(3),
    clip_len: int = Form(30),
    custom_clips: str = Form(""),
    normalize_audio: bool = Form(True),
    quality: str = Form("balanced"),
    pad_color: str = Form("#11151C"),
    theme_id: str = Form("d01_braun_swiss_orange"),
    headline: str = Form(""),
    keywords: str = Form(""),
    broll_category: str = Form("auto"),
    include_broll: bool = Form(True),
    enable_zooms: bool = Form(True),
    enable_sfx: bool = Form(True),
    trim_silences: bool = Form(True),
    enable_subtitles: bool = Form(False),
    export_srt: bool = Form(True),
    ai_provider: str = Form("off"),
    edit_prompt: str = Form(""),
    x_ai_api_key: str | None = Header(default=None),
    user: dict = Depends(require_user),
) -> dict:
    ff = check_ffmpeg()
    if not ff["available"]:
        raise HTTPException(
            status_code=503,
            detail="FFmpeg is not installed on this server yet. Install ffmpeg and retry.",
        )

    if output_format not in FORMAT_PRESETS:
        raise HTTPException(status_code=400, detail=f"Unsupported format: {output_format}")
    if framing not in {"crop", "blur", "pad"}:
        raise HTTPException(status_code=400, detail=f"Unsupported framing: {framing}")
    if mode not in {"auto_edit", "auto_shorts", "convert_full", "custom_trim"}:
        raise HTTPException(status_code=400, detail=f"Unsupported mode: {mode}")
    if quality not in QUALITY_PRESETS:
        raise HTTPException(status_code=400, detail=f"Unsupported quality: {quality}")
    if mode == "custom_trim" and not custom_clips.strip():
        raise HTTPException(status_code=400, detail="Provide at least one clip range (e.g. 0-30, 45-75).")

    safe_name = _safe_filename(file.filename or "video.mp4")
    ext = Path(safe_name).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video type '{ext}'. Allowed: {', '.join(sorted(VIDEO_EXTS))}",
        )

    # Guard against filling disk on small EC2 instances (RAM stays flat via 1MB streaming)
    free_bytes = shutil.disk_usage(DATA_DIR).free
    if free_bytes < int(MIN_FREE_DISK_GB * (1024**3)):
        raise HTTPException(
            status_code=507,
            detail=f"Server disk space is low ({free_bytes / (1024**3):.1f} GB free). Delete old jobs and retry.",
        )

    # Stream upload directly to disk with configurable cap (0 = unlimited)
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024 if MAX_UPLOAD_MB > 0 else 0
    temp_path = job_manager.uploads_dir / f"{uuid.uuid4().hex}_{safe_name}"
    written = 0
    try:
        with temp_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if max_bytes and written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds {MAX_UPLOAD_MB} MB upload limit.",
                    )
                if free_bytes - written < int(0.5 * (1024**3)):
                    raise HTTPException(
                        status_code=507,
                        detail="Insufficient free disk space to store this upload.",
                    )
                out.write(chunk)
    except HTTPException:
        temp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {exc}") from exc
    finally:
        await file.close()

    if written == 0:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    options = ProcessOptions(
        output_format=output_format,
        framing=framing,
        mode=mode,
        max_clips=max(1, min(10, int(max_clips))),
        clip_len=max(5, min(180, int(clip_len))),
        custom_clips=custom_clips.strip(),
        normalize_audio=bool(normalize_audio),
        quality=quality,
        pad_color=pad_color.strip() or "#11151C",
        theme_id=theme_id.strip() or "d01_braun_swiss_orange",
        headline=headline.strip()[:80],
        keywords=keywords.strip()[:200],
        broll_category=broll_category.strip() or "auto",
        include_broll=bool(include_broll),
        enable_zooms=bool(enable_zooms),
        enable_sfx=bool(enable_sfx),
        trim_silences=bool(trim_silences),
        enable_subtitles=bool(enable_subtitles),
        export_srt=bool(export_srt),
        ai_provider=(ai_provider or "off").strip().lower() if (ai_provider or "off").strip().lower() in {"off", "gemini", "openai", "auto"} else "off",
        edit_prompt=(edit_prompt or "").strip()[:600],
    )
    return job_manager.create_job(
        safe_name, temp_path, options,
        ai_api_key=(x_ai_api_key or "").strip(),
        user=user,
    )


def _assert_job_access(job: dict, user: dict) -> None:
    if user.get("role") == "admin":
        return
    if job.get("user_id") and job["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You do not have access to this job.")


@app.get("/api/jobs")
def list_jobs(user: dict = Depends(require_user)) -> dict:
    scope = None if user.get("role") == "admin" else user["id"]
    return {"jobs": job_manager.list_jobs(limit=25, user_id=scope)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, user: dict = Depends(require_user)) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    _assert_job_access(job, user)
    return job


@app.post("/api/jobs/{job_id}/purge-media")
def purge_job_media(job_id: str, user: dict = Depends(require_user)) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    _assert_job_access(job, user)
    job_manager.purge_job_media(job_id)
    return {"purged": True, "id": job_id}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str, user: dict = Depends(require_user)) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    _assert_job_access(job, user)
    job_manager.delete_job(job_id)
    return {"deleted": True, "id": job_id}


@app.get("/api/jobs/{job_id}/files/{filename}")
def serve_output_file(
    job_id: str,
    filename: str,
    download: bool = Query(default=False),
    user: dict = Depends(require_user),
):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    _assert_job_access(job, user)
    paths = job_manager.get_job_paths(job_id)
    if not paths:
        raise HTTPException(status_code=404, detail="Job not found.")
    _, out_dir = paths
    safe_name = Path(filename).name
    target = (out_dir / safe_name).resolve()
    if out_dir.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")

    media_type = "application/x-subrip" if target.suffix.lower() == ".srt" else "video/mp4"
    if download:
        return FileResponse(target, media_type=media_type, filename=safe_name)
    return FileResponse(target, media_type=media_type)


@app.get("/api/jobs/{job_id}/zip")
def download_job_zip(job_id: str, user: dict = Depends(require_user)):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    _assert_job_access(job, user)
    paths = job_manager.get_job_paths(job_id)
    if not paths:
        raise HTTPException(status_code=404, detail="Job not found.")
    _, out_dir = paths
    files = sorted(p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".srt"})
    if not files:
        raise HTTPException(status_code=404, detail="No rendered files available.")

    zip_path = out_dir / f"video_studio_{job_id}.zip"
    if not zip_path.exists():
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            for f in files:
                zf.write(f, arcname=f.name)
    return FileResponse(zip_path, media_type="application/zip", filename=zip_path.name)


@app.get("/api/disk")
def disk_usage(_admin: dict = Depends(require_admin)) -> dict:
    usage = shutil.disk_usage(DATA_DIR)
    return {
        "free_gb": round(usage.free / (1024**3), 2),
        "total_gb": round(usage.total / (1024**3), 2),
    }


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/login")
def login_page(request: Request):
    if job_manager.auth.get_user_from_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(url="/dashboard", status_code=302)
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/dashboard")
def dashboard_page(request: Request):
    if not job_manager.auth.get_user_from_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(url="/login?next=/dashboard", status_code=302)
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/")
def index(request: Request):
    if not job_manager.auth.get_user_from_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(url="/login?next=/", status_code=302)
    return FileResponse(STATIC_DIR / "index.html")


@app.exception_handler(404)
async def custom_404(_request, exc):
    return JSONResponse(status_code=404, content={"detail": getattr(exc, "detail", "Not found")})
