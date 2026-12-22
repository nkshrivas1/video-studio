# Video Studio — Modular Architecture & Extension Guide

## Core Design Principle
**AI generates the creative structure once as validated JSON — never executable code.**
Users can edit, reorder, restyle, preview, and re-export compositions repeatedly with **zero additional AI calls**.

---

## 1. Storage & Source of Truth (`DB_BACKEND`)

| Mode | Behavior | Recommended For |
| --- | --- | --- |
| `auto` (default) | SQLite primary + PostgreSQL mirror with `sync_outbox` retry queue | Local development |
| `postgres` | PostgreSQL is authoritative source of truth; local SQLite acts as fast read-cache hydrated on boot; fails fast if `POSTGRES_URL` unreachable | Production / Docker Compose / EC2 |
| `sqlite` | SQLite only (zero external DB needed) | Offline tests / single-machine use |

Tables synced across SQLite & PostgreSQL: `users`, `sessions` (SHA-256 `token_hash` only), `otp_codes` (HMAC-SHA256 peppered), `rate_limits`, `jobs` (leases, heartbeats, retries, S3 keys, AI cost), `user_styles`, `compositions`, and `render_cache`.

---

## 2. Job Reliability & Worker Scaling
- **Atomic Claiming**: `JobManager.claim_job()` transitions `queued -> processing` with a conditional `UPDATE ... WHERE status='queued' AND (next_retry_at IS NULL OR next_retry_at <= now)`, eliminating duplicate execution.
- **Heartbeats & Stale-Lease Reaper**: Active worker threads update `heartbeat_at` and `lease_expires_at` every 5s. `reap_stale_jobs()` recovers stuck jobs with exponential backoff when retries remain.
- **Cooperative Cancellation**: Cancelling a `queued` job releases its upload immediately; cancelling a `processing` job sets a `threading.Event` checked inside FFmpeg loops (`processor.py`, `auto_editor.py`).
- **Admin Telemetry**:
  - `GET /api/health` — full component status
  - `GET /api/health/ready` — Kubernetes/Docker readiness probe
  - `GET /api/workers` — active worker heartbeats, outbox backlog, cache stats

---

## 3. Engine-Independent Scene Schema (`scene_schema.py`)
All motion graphics, callouts, B-roll, subtitles, and SFX live inside a single Pydantic v2 `Composition` JSON document:
- **Tracks**: `video`, `graphics`, `text`, `subtitles`, `audio`, `image`
- **JSON-Configurable Scene Types**: `kinetic_title`, `lower_third`, `callout_card`, `metric_pulse`, `checklist_card`, `product_reveal`, `infographic_bar`, `cinematic_caption`, `broll_scene`, `image_overlay`, `transition`, `audio_sfx`
- **Deterministic Content Hash**: `compute_scene_hash(scene, theme, width, height, fps, quality_tier, renderer_backend)` tracks every render dependency for safe cache invalidation.

---

## 4. Renderer Plugin Architecture (`renderers/`)
Implement `RendererBackend` from `renderers/base.py` and register it with `renderers.registry.register_backend()`:
- `pillow` (default, CPU-only, zero browser overhead) — wraps `motion_graphics.py` and adds `product_reveal`, `infographic_bar`, and `cinematic_caption`.
- `hyperframes` (optional) — converts validated `Composition` JSON into escaped HTML/CSS/SVG templates and invokes `HYPERFRAMES_BIN` when installed; falls back cleanly to `pillow` otherwise.

---

## 5. Scene-Level Caching & Incremental Previews (`cache_manager.py`, `composition_renderer.py`)
- Disk cache layout: `data/cache/scenes/`, `data/cache/thumbnails/`, `data/cache/assets/`
- Strictly separates `preview` (`640x360`, `15fps`, `ultrafast`, `crf 30`) from `final` (`1080p`, `30fps`, `crf 21`).
- Unchanged scenes reuse cached MP4 segments directly via FFmpeg `-c copy` concat.
- Bounded LRU eviction via `CACHE_MAX_MB` (default `512` MB).

---

## 6. AI Provider Orchestration (`ai_providers/`)
- Preserves **Gemini Flash** and **OpenAI GPT-4o-mini** with ephemeral BYOK (`X-AI-Api-Key`).
- Adds local **Ollama** adapter (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, always `$0.00` cost).
- All provider JSON passes through Pydantic `validate_ai_beat_payload()` — unsafe fields and invalid timestamps are discarded cleanly.
- Actual per-model token cost accounting lives in `ai_providers/pricing.py`.

---

## 7. API Endpoints Added
- `GET/POST /api/compositions`
- `GET/PUT/DELETE /api/compositions/{comp_id}`
- `POST /api/compositions/{comp_id}/preview`
- `POST /api/compositions/{comp_id}/export`
- `GET /api/compositions/{comp_id}/render/{preview|final}`
- `GET /api/compositions/{comp_id}/scenes/{scene_id}/thumbnail`
- `GET /api/renderers`
- `GET /api/cache/stats` · `POST /api/cache/prune`
- `GET /api/health/ready` · `GET /api/workers`
- UI route: `/editor` (multi-track timeline, drag-and-drop, inspector, subtitles, undo/redo, autosave)

---

## 8. Browser-Side Offload Evaluation (Affordable CPU-Only Hosting)

| Technology | Suitability for Video Studio | Recommendation |
| --- | --- | --- |
| **Web Workers** | Waveform previews, subtitle timing validation, undo/redo JSON diffs, client-side timeline scrubbing | **Adopt progressively** — zero server cost, universal browser support, keeps main UI thread at 60fps |
| **WebCodecs API** | Client-side frame extraction, thumbnail strips, lightweight local cuts/previews on Chromium/Safari | **Optional enhancement** — can cut server CPU load for short previews, keep FFmpeg server-side as universal fallback (Firefox support & codec variance) |
| **WebGPU** | Real-time shader transitions & high-FPS canvas compositing in editor | **Defer / optional** — hardware & driver coverage still uneven; keep CPU HTML5 Canvas/thumbnail previews as default so low-end laptops and cheap EC2 instances remain fully supported |
