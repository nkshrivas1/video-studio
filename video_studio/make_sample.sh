#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_FILE="${1:-$BASE_DIR/sample_16x9.mp4}"

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "Error: ffmpeg is required. Install with: brew install ffmpeg"
    exit 1
fi

echo "Generating 25-second 1080p sample video at: $OUT_FILE"
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "testsrc2=size=1920x1080:rate=30:duration=25" \
    -f lavfi -i "sine=frequency=440:duration=25" \
    -c:v libx264 -preset ultrafast -crf 24 -pix_fmt yuv420p \
    -c:a aac -b:a 128k \
    "$OUT_FILE"

echo "Created $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"
