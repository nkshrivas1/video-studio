#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$BASE_DIR"

# Prefer Python 3.13 / 3.12 / 3.11 if available (macOS Homebrew), else python3
PYTHON_BIN="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)"

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment with $PYTHON_BIN..."
    "$PYTHON_BIN" -m venv .venv
fi

source .venv/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    echo ""
    echo "WARNING: ffmpeg / ffprobe not found on PATH."
    echo "Install it on macOS with: brew install ffmpeg"
    echo "(The UI will still open, and processing will activate once ffmpeg is installed.)"
    echo ""
fi

PORT="${PORT:-8000}"
HOST="${HOST:-127.0.0.1}"
echo "Starting Video Studio at http://$HOST:$PORT"
exec uvicorn app:app --host "$HOST" --port "$PORT"
