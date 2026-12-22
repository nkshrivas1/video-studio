#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Hostinger Ubuntu VPS - Always-On Video Automation Setup (Antigravity + FFmpeg)
# Run once after uploading vps_folder to your Ubuntu VPS:
#   cd ~/vps_folder && chmod +x *.sh && ./setup.sh
# ==============================================================================

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "============================================================"
echo "  Setting up Always-On Video Shorts Pipeline in:"
echo "  $BASE_DIR"
echo "============================================================"

# 1. Create required directories
mkdir -p "$BASE_DIR/incoming" "$BASE_DIR/shorts" "$BASE_DIR/processed" "$BASE_DIR/logs"

# 2. Fix Windows line endings if uploaded from Windows & make scripts executable
for f in "$BASE_DIR"/*.sh "$BASE_DIR"/*.py; do
    [ -f "$f" ] && sed -i 's/\r$//' "$f"
done
chmod +x "$BASE_DIR"/*.sh "$BASE_DIR"/*.py

# 3. Install system dependencies (ffmpeg + python3 + curl + util-linux for flock)
echo "[1/4] Installing ffmpeg, python3, curl, tree..."
if command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
else
    SUDO=""
fi
$SUDO apt-get update -y
$SUDO apt-get install -y ffmpeg python3 curl tree util-linux

# 4. Install Antigravity CLI (agy) if not already installed
echo "[2/4] Checking Antigravity CLI (agy)..."
export PATH="$HOME/.local/bin:$HOME/.antigravity/bin:/usr/local/bin:$PATH"
if ! command -v agy >/dev/null 2>&1; then
    echo "Installing Antigravity CLI (agy)..."
    curl -fsSL https://antigravity.google/cli/install.sh | bash
    export PATH="$HOME/.local/bin:$HOME/.antigravity/bin:/usr/local/bin:$PATH"
else
    echo "agy is already installed at: $(command -v agy)"
fi

# 5. Install cron job (runs every 10 minutes)
echo "[3/4] Installing 10-minute cron job..."
CRON_TAG="# agy-vps-shorts-pipeline"
CRON_CMD="*/10 * * * * $BASE_DIR/run_job.sh >> $BASE_DIR/logs/cron.log 2>&1 $CRON_TAG"

(crontab -l 2>/dev/null | grep -v "$CRON_TAG" || true; echo "$CRON_CMD") | crontab -

echo "[4/4] Setup complete!"
echo ""
echo "Active crontab:"
crontab -l | grep "$CRON_TAG" || true
echo ""
echo "============================================================"
echo "  NEXT STEPS:"
echo "  1. Authenticate agy once (required for headless cron):"
echo "     agy"
echo "     (sign in, then press Ctrl+D twice or type /exit)"
echo ""
echo "  2. Drop any .mp4/.mov/.mkv file into:"
echo "     $BASE_DIR/incoming/"
echo "     (Or generate a quick test video: ./make_demo_video.sh)"
echo ""
echo "  3. Trigger immediately for a live demo (or wait 10 mins):"
echo "     ./run_job.sh"
echo ""
echo "  4. Watch logs live:"
echo "     tail -f $BASE_DIR/logs/cron.log"
echo "============================================================"
