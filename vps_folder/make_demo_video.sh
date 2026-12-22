#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Generates a realistic 90-second 1080p test video directly inside incoming/
# Useful for filming a quick live demo without waiting to upload a huge file!
# ==============================================================================

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_FILE="$BASE_DIR/incoming/demo_podcast_$(date +%H%M%S).mp4"

mkdir -p "$BASE_DIR/incoming"

echo "Generating 90-second 1080p demo video at: $OUT_FILE"
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "testsrc2=size=1920x1080:rate=30:duration=90" \
    -f lavfi -i "sine=frequency=440:duration=90" \
    -c:v libx264 -preset ultrafast -crf 24 -pix_fmt yuv420p \
    -c:a aac -b:a 128k \
    "$OUT_FILE"

echo "Done! Created: $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"
echo "Now wait for cron (every 10 mins) or run: ./run_job.sh"
