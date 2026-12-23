#!/usr/bin/env bash
set -euo pipefail

# One-time Ubuntu EC2 bootstrap for Video Studio (Docker + Compose + Caddy HTTPS).
# Works on both ARM64 Graviton (t4g/c7g) and x86_64 (t3/c6i) Ubuntu 22.04 / 24.04.

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$BASE_DIR"

echo "=== [1/3] Installing Docker & Compose plugin ==="
if ! command -v docker >/dev/null 2>&1; then
    sudo apt-get update -y
    sudo apt-get install -y ca-certificates curl
    curl -fsSL https://get.docker.com | sudo sh
    sudo usermod -aG docker "$USER" || true
fi

echo "=== [2/3] Preparing .env ==="
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "Created .env from .env.example. Edit DOMAIN and ACCESS_TOKEN before going live!"
fi

mkdir -p data/uploads data/outputs data/cache data/style_refs styles

echo "=== [3/3] Starting Video Studio + Caddy ==="
sudo docker compose up -d --build

echo ""
echo "Done! Ensure your EC2 Security Group allows inbound TCP 80 and 443"
echo "and your domain DNS A record points to this EC2 Elastic IP."
echo "Check logs with: sudo docker compose logs -f"
