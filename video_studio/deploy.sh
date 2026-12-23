#!/usr/bin/env bash
set -euo pipefail

# Zero-fluff production deploy script run by GitHub Actions (or manually on EC2).
# Keeps persistent volumes intact (.env, data/, PostgreSQL pg_data, Caddy certs).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -f ".env" ]; then
    echo "ERROR: .env missing in $SCRIPT_DIR. Copy .env.example -> .env and configure secrets first."
    exit 1
fi

mkdir -p data/uploads data/outputs data/cache data/style_refs styles

DOCKER_CMD="docker compose"
if ! docker info >/dev/null 2>&1; then
    DOCKER_CMD="sudo docker compose"
fi

echo "=== [1/4] Building & starting containers ==="
$DOCKER_CMD up -d --build --remove-orphans

echo "=== [2/4] Waiting for readiness probe (/api/health/ready) ==="
READY=0
for i in $(seq 1 30); do
    if $DOCKER_CMD exec -T video-studio curl -fsS http://127.0.0.1:8000/api/health/ready >/dev/null 2>&1; then
        READY=1
        echo "Service ready after ${i} attempt(s)."
        break
    fi
    sleep 2
done

if [ "$READY" -ne 1 ]; then
    echo "ERROR: Readiness check failed! Recent logs:"
    $DOCKER_CMD logs --tail=60 video-studio
    exit 1
fi

echo "=== [3/4] Active services ==="
$DOCKER_CMD ps

echo "=== [4/4] Cleaning dangling Docker images (saves EBS disk) ==="
if ! docker info >/dev/null 2>&1; then
    sudo docker image prune -f
else
    docker image prune -f
fi

echo "Deploy complete!"
