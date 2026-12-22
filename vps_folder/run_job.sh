#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Cron runner: executes every 10 minutes
# - Uses flock so overlapping cron runs never collide
# - Exits immediately (0 tokens used) if incoming/ has no new videos
# - Invokes Antigravity CLI (agy) in headless mode to process new videos
#   (Falls back to direct cut_shorts.py if MODE=direct or agy isn't logged in)
# ==============================================================================

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INCOMING_DIR="$BASE_DIR/incoming"
SHORTS_DIR="$BASE_DIR/shorts"
PROCESSED_DIR="$BASE_DIR/processed"
LOG_DIR="$BASE_DIR/logs"
LOCK_FILE="$LOG_DIR/pipeline.lock"

mkdir -p "$INCOMING_DIR" "$SHORTS_DIR" "$PROCESSED_DIR" "$LOG_DIR"

# Cron has a minimal PATH; add common install locations for agy & ffmpeg
export PATH="$HOME/.local/bin:$HOME/.antigravity/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

timestamp() {
    date "+%Y-%m-%d %H:%M:%S"
}

# Prevent overlapping runs if a long video is still rendering
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "[$(timestamp)] Previous job still running. Skipping this tick."
    exit 0
fi

# Check if any video files exist in incoming/
shopt -s nullglob nocaseglob
VIDEOS=("$INCOMING_DIR"/*.mp4 "$INCOMING_DIR"/*.mov "$INCOMING_DIR"/*.mkv "$INCOMING_DIR"/*.webm)
shopt -u nullglob nocaseglob

if [ ${#VIDEOS[@]} -eq 0 ]; then
    echo "[$(timestamp)] No new videos in incoming/. Standing by."
    exit 0
fi

# Wait briefly and verify files are not mid-upload (size stable over 2s)
READY_VIDEOS=()
for v in "${VIDEOS[@]}"; do
    size1=$(stat -c%s "$v" 2>/dev/null || echo 0)
    sleep 2
    size2=$(stat -c%s "$v" 2>/dev/null || echo 0)
    if [ "$size1" -gt 0 ] && [ "$size1" -eq "$size2" ]; then
        READY_VIDEOS+=("$v")
    else
        echo "[$(timestamp)] Skipping $(basename "$v") (still uploading...)"
    fi
done

if [ ${#READY_VIDEOS[@]} -eq 0 ]; then
    echo "[$(timestamp)] All detected files are still uploading. Will retry next tick."
    exit 0
fi

echo "============================================================"
echo "[$(timestamp)] Found ${#READY_VIDEOS[@]} ready video(s):"
for v in "${READY_VIDEOS[@]}"; do
    echo "  - $(basename "$v")"
done

MODE="${MODE:-agy}"

if [ "$MODE" = "agy" ] && command -v agy >/dev/null 2>&1; then
    echo "[$(timestamp)] Launching Antigravity CLI (agy) headless agent..."
    READY_LIST="$(printf -- '- %s\n' "${READY_VIDEOS[@]}")"
    PROMPT_CONTENT="$(cat "$BASE_DIR/agy_prompt.txt")"$'\n\nReady video file(s) to process right now:\n'"$READY_LIST"
    cd "$BASE_DIR"

    if agy -p "$PROMPT_CONTENT" --dangerously-skip-permissions --output-format text; then
        echo "[$(timestamp)] Antigravity (agy) completed successfully."
    else
        echo "[$(timestamp)] agy exited with an error (e.g. not signed in yet). Falling back to direct FFmpeg pipeline..."
        for v in "${READY_VIDEOS[@]}"; do
            python3 "$BASE_DIR/cut_shorts.py" --file "$v" --shorts "$SHORTS_DIR" --processed "$PROCESSED_DIR"
        done
    fi
else
    echo "[$(timestamp)] Running direct FFmpeg pipeline (MODE=$MODE)..."
    for v in "${READY_VIDEOS[@]}"; do
        python3 "$BASE_DIR/cut_shorts.py" --file "$v" --shorts "$SHORTS_DIR" --processed "$PROCESSED_DIR"
    done
fi

echo "[$(timestamp)] Run finished."
echo "============================================================"
