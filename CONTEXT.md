# Video Studio — Project Structure & Features Context

Last updated: 2026-12-22

## Overview
**Video Studio** is a full-stack web app for low-credit, automated video editing and multi-format rendering, designed to run locally and deploy cleanly on AWS EC2 with Docker Compose, PostgreSQL 17, Caddy auto-HTTPS, SMTP OTP verification, and optional Amazon S3 direct uploads.

## Repository Layout
```text
AI Video Edit - Assets/
├── .gitignore                        # Excludes heavy media, .env, .venv, data/, __pycache__, .DS_Store, ._*
├── CONTEXT.md                        # This project context file
├── cwh_style_videos_long_prompt.txt  # Master 16:9 YouTube editing prompt specification
├── timeline_edit_prompt.txt          # Code-rendered cinematic timeline prompt specification
├── vps_folder/                       # Legacy standalone Ubuntu cron + agy/FFmpeg Shorts script kit
├── Styles folder used in the video/  # Local asset library (recipes & 2.5 MB SFX in Git; B-rolls/stills ignored)
└── video_studio/                     # Main full-stack web app (local + AWS EC2 Docker)
    ├── app.py                        # FastAPI server: auth, OTP, styles, S3 presign, queue, analytics, CSV
    ├── auth.py                       # scrypt hashing, HttpOnly sessions, SHA-256 OTP verify/reset, roles
    ├── mailer.py                     # Stdlib SMTP HTML/plain-text OTP mailer (+ local console dev fallback)
    ├── pg_store.py                   # PostgreSQL 17 mirror/sync (users, jobs JSONB, user_styles)
    ├── s3_store.py                   # Optional S3 presigned direct PUT/GET storage (IAM Role friendly)
    ├── jobs.py                       # Bounded SQLite worker pool, queue caps/positions, cancel, TTL purge
    ├── processor.py                  # Core FFmpeg format/framing/mode dispatcher (0-credit modes + auto_edit)
    ├── auto_editor.py                # End-to-end auto-editor: Whisper -> retakes -> xfade/acrossfade -> PiP/SFX
    ├── audio_director.py             # Local Whisper transcription, retake cutter, strict B-roll, optional LLM
    ├── motion_graphics.py            # Pillow+NumPy graphic cards, custom dark/light themes, palette extractor, SRT
    ├── static/
    │   ├── index.html / app.js       # Studio UI (upload, style builder modal, edit prompt, live queue/jobs)
    │   ├── login.html / login.js     # Two-panel Sign In / Create Account / 6-box OTP / Forgot Password UI
    │   ├── dashboard.html / .js      # Analytics & per-video credits dashboard, SVG charts, CSV, admin users
    │   └── styles.css                # Shared Swiss/Braun light-theme design system
    ├── Dockerfile                    # python:3.12-slim + ffmpeg + system fonts (ARM64 & x86_64)
    ├── docker-compose.yml            # PostgreSQL 17 + Video Studio (+ ./styles mount) + Caddy auto-HTTPS
    ├── Caddyfile                     # Reverse proxy (4 GB max upload) + automatic TLS cert renewal
    ├── setup_ec2.sh                  # One-command Ubuntu EC2 Docker bootstrap
    ├── run_local.sh / make_sample.sh # Local launcher & 25s 1080p demo clip generator
    ├── requirements.txt              # fastapi, uvicorn, pillow, numpy, faster-whisper, dotenv, psycopg, boto3
    ├── .env / .env.example           # Local config (gitignored) & documented EC2 template
    └── data/                         # Runtime only (gitignored): jobs.db, uploads/, outputs/, style_refs/
```

## Core Features

### 1. Video Processing & Formats (`processor.py`)
- **Output formats:** `9:16` (`1080x1920`), `16:9` (`1920x1080`), `1:1` (`1080x1080`), `4:5` (`1080x1350`), `Original`
- **Framing:** `Center Fill` (`crop`), `Blur Background` (`blur`), `Clean Bars` (`pad`)
- **Modes:** `Smart Auto-Edit` (default), `Auto Shorts`, `Convert Full`, `Custom Ranges` (`-c copy` fast path when keeping source ratio/audio)
- **Quality & audio:** `Fast` (CRF 24), `Balanced` (CRF 22), `High` (CRF 19), optional `-14 LUFS` loudness normalization

### 2. Smart Auto-Edit & Motion Graphics (`auto_editor.py`, `audio_director.py`, `motion_graphics.py`)
- **Local Whisper (`faster-whisper` `base`, `int8`, FFmpeg-decoded):** Transcribes audio on CPU (`0` AI credits) with word-level timestamps (English, Hindi, Hinglish).
- **Retake & silence cutting:** Removes repeated n-grams, word stumbles, and `"video editing instruction"` cues (keeping the later clean take), plus adaptive silence trimming with a `0.55s` natural end hold.
- **Smooth transitions:** `90ms` overlapping video `xfade` + equal-power quarter-sine `acrossfade` (`qsin`), gentle alternating zooms (`1.00 <-> 1.06 <-> 1.07`), and `0.40s` motion-blurred circular PiP morphs.
- **Full-video audio-synced graphics:** Paces beats across the entire video (no 2–3 graphic cap):
  - `kinetic_title`, `callout_card`, `metric_pulse`, `checklist_card`, floating `lower_third` badges, and strictly relevant lazy-loaded `B-Roll + PiP` cutaways.
  - Synced subtle SFX from `Styles folder used in the video/sound_effects/` (up to `60` cues per video).
- **Subtitles:** Optional burned-in floating subtitle pills with active-word theme highlight + synchronized downloadable `.srt`.
- **Optional transcript-only AI Director:** `Gemini Flash` (auto-discovers active Flash model via live model catalog) or `OpenAI gpt-4o-mini`. Sends only the compact text transcript (never video frames), tracks exact tokens & est. USD cost, supports a `Test Key` endpoint, and keeps user-entered keys strictly in browser `sessionStorage` / memory (`X-AI-Api-Key`).

### 3. Custom Saved Styles & Per-Edit Prompts
- **`+ Save My Style` modal:** Users save reusable light or dark themes (BG, Card, Text, Accent colors, grid style, card style, saved style prompt, and optional reference image with `0`-credit Pillow color extraction), persisted per user in SQLite + PostgreSQL (`user_styles`).
- **`Custom Edit Prompt`:** Per-video instructions fed into AI retake cutting & visual planning (and honored locally for directives like `no zooms` / `no b-roll`).

### 4. Auth, SMTP OTP & Security (`auth.py`, `mailer.py`)
- `scrypt` password hashing, `HttpOnly` `vs_session` cookies (`24h` or `30d` remember-me), brute-force rate limiting (`8` fails / `5m` -> `429`), and role-based access (`admin` / `user`).
- **6-digit Email OTP verification** on Sign Up & unverified logins + **Forgot Password** reset (SHA-256 hashed OTPs, `10m` expiry, `5` attempts, `30s` resend cooldown). Uses stdlib SMTP (`STARTTLS`/`SSL`), falling back to console logging when `SMTP_HOST` is blank and `OTP_DEV_CONSOLE=true`.

### 5. Analytics Dashboard & Persistence (`pg_store.py`, `dashboard.html/.js`)
- Dual persistence: **SQLite** (primary local runtime) synced live to **PostgreSQL 17** (`video_studio` locally; `postgres:17-alpine` in Docker Compose).
- **Zero-video-retention policy:** Raw uploads delete immediately; rendered MP4/ZIP/SRT delete after `FILE_RETENTION_MINUTES` (default `15`, or immediately via `Clear File`); all metadata, transcripts, beat tables, and credit spend remain saved until the user deletes them.
- **Dashboard (`/dashboard`):** KPI cards, Daily Activity & Credits-by-User charts, filterable per-video table, CSV export, live `Queue` / `S3` / `PostgreSQL` status pills, and admin user management.

### 6. Managed Queue & Optional S3 Storage (`jobs.py`, `s3_store.py`)
- **Queue limits:** `MAX_CONCURRENT_JOBS=1`, `MAX_QUEUE_SIZE=20` (`HTTP 429` before upload), `MAX_ACTIVE_PER_USER=2`, live `#position` indicator, `Cancel` button for queued jobs, and automatic re-queue of S3 jobs on restart.
- **S3 direct upload/download** (enabled when `S3_BUCKET` is set): presigned browser -> S3 `PUT`, worker downloads 1 active job at a time (same region = `$0/GB`), uploads output to S3, deletes raw S3 input + local temp files immediately, and serves presigned `GET` redirects.

## Key Environment Variables (`.env`)
- **Server / Storage:** `DOMAIN`, `MAX_UPLOAD_MB` (`4096`), `MIN_FREE_DISK_GB` (`2.0`), `FILE_RETENTION_MINUTES` (`15`), `STYLES_DIR` (`/app/styles` in Docker)
- **Queue:** `MAX_CONCURRENT_JOBS` (`1`), `MAX_QUEUE_SIZE` (`20`), `MAX_ACTIVE_PER_USER` (`2`)
- **Amazon S3 (optional):** `S3_BUCKET`, `S3_REGION`, `S3_PREFIX`, `S3_PRESIGN_TTL_SEC` (`3600`)
- **PostgreSQL:** `POSTGRES_URL`, `POSTGRES_PASSWORD`
- **Auth & SMTP:** `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `ADMIN_NAME`, `ALLOW_SIGNUP`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_FROM_NAME`, `SMTP_USE_TLS`, `SMTP_USE_SSL`, `OTP_DEV_CONSOLE`
- **AI Director (optional):** `GEMINI_API_KEY`, `OPENAI_API_KEY`, `WHISPER_MODEL` (`base` or `small`)

## Deployment Quick Reference
- **Local:** `./video_studio/run_local.sh` -> `http://127.0.0.1:8000`
- **EC2 update:** `cd ~/video-studio-repo/video_studio && git pull && sudo docker compose up -d --build`
- **Upload B-rolls/stills once:** `rsync -avz --exclude '._*' --exclude '.DS_Store' "./Styles folder used in the video/" ubuntu@<EC2_IP>:~/video-studio-repo/video_studio/styles/`
