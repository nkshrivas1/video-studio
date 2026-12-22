# Third-Party Licenses & Attribution Audit

Video Studio is a modular FastAPI monolith built exclusively on permissive/standard open-source components. Keep this document updated whenever adding dependencies or renderer plugins.

## Python Runtime Dependencies (`requirements.txt`)

| Package | Typical License | Role | Notes |
| --- | --- | --- | --- |
| `fastapi` | MIT | HTTP API framework | No copyleft obligations |
| `uvicorn` | BSD-3-Clause | ASGI server | No copyleft obligations |
| `python-multipart` | Apache-2.0 | Multipart form/video uploads | No copyleft obligations |
| `python-dotenv` | BSD-3-Clause | `.env` configuration loader | No copyleft obligations |
| `pydantic` | MIT | Scene JSON & API schema validation | Bundled with FastAPI |
| `Pillow` | MIT-CMU | Motion graphics, cards, text & subtitles | Permissive |
| `numpy` | BSD-3-Clause | Frame compositing & audio buffers | Permissive |
| `faster-whisper` | MIT | Local CPU speech transcription (CTranslate2) | Whisper model weights are MIT |
| `psycopg[binary]` | LGPL-3.0 | PostgreSQL client driver | Dynamic Python dependency; verify compliance if redistributing static bundles |
| `boto3` | Apache-2.0 | Optional Amazon S3 presigned uploads/storage | Only loaded when `S3_BUCKET` is set |

## External Binaries & Services

| Component | Typical License | Role | Important Compliance Note |
| --- | --- | --- | --- |
| `FFmpeg` / `ffprobe` | LGPL-2.1+ or GPL-2.0+ (depends on build flags) | Video decode/encode, xfade, loudnorm | **Debian/Homebrew builds with `libx264` are GPL-2.0+.** Invoked as a standalone subprocess (not linked in-process). Audit build flags before redistributing Docker images commercially. |
| `PostgreSQL 17` | PostgreSQL License (permissive) | Production source-of-truth database | Optional in local dev (SQLite stdlib fallback) |
| `Caddy 2` | Apache-2.0 | Reverse proxy & automatic HTTPS | Containerized sidecar |
| `DejaVu` / `Liberation` fonts | Bitstream Vera / SIL OFL | Fallback container fonts | Safe for server-side rasterization |

## Optional External Backends (Not Bundled)

| Backend | Status | Integration Boundary |
| --- | --- | --- |
| `HyperFrames` | Optional CLI plugin | Invoked out-of-process via `HYPERFRAMES_BIN` / PATH only when installed; core app does not depend on or bundle HyperFrames code. Review HyperFrames' own license terms before enabling in commercial deployments. |
| `Ollama` | Optional local HTTP API | Communicates via HTTP (`OLLAMA_BASE_URL`); check individual downloaded model licenses (Llama, Qwen, Gemma, etc.). |
| Gemini / OpenAI APIs | Optional BYOK cloud APIs | Governed by provider API Terms of Service; BYOK keys remain ephemeral in memory. |

## Dev/Test Dependencies (`requirements-dev.txt`)
- `pytest` (MIT)
- `httpx` (BSD-3-Clause)
