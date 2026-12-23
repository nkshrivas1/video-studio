# GitHub Actions CI/CD Deploy Setup

This repository ships with [`.github/workflows/ci-deploy.yml`](../../.github/workflows/ci-deploy.yml):

1. **`test` job** (every push & PR to `main`):
   - Runs Python syntax checks (`py_compile`), JS syntax checks (`node --check`), template schema validation (60 templates), `pytest`, `docker compose config`, and a Docker image smoke build.
2. **`deploy` job** (pushes to `main` or manual `Run workflow`):
   - Connects to your EC2 instance over SSH using native OpenSSH (no third-party SSH action needed).
   - Pulls `origin/main` and runs `video_studio/deploy.sh`.
   - Waits for `/api/health/ready` (`200 OK`) and prunes dangling Docker images to protect EC2 disk space.

---

## Step 1: One-Time EC2 Preparation

SSH into your Ubuntu EC2 instance and clone the repo once:

```bash
git clone https://github.com/nkshrivas1/video-studio.git ~/video-studio
cd ~/video-studio/video_studio
cp .env.example .env
nano .env
```

Set at minimum in `video_studio/.env`:
- `DOMAIN` (your DNS A record pointing to the EC2 Elastic IP)
- `DB_BACKEND=postgres`
- `POSTGRES_PASSWORD` (strong password)
- `ADMIN_EMAIL` and `ADMIN_PASSWORD` (strong password)
- `SECRET_KEY` (generate with `openssl rand -hex 32`)
- Optional: `S3_BUCKET`, `SMTP_*`, `GEMINI_API_KEY`, `OPENAI_API_KEY`

Bootstrap Docker & start the stack once:

```bash
chmod +x setup_ec2.sh deploy.sh
./setup_ec2.sh
```

Ensure EC2 Security Group allows inbound **TCP 80**, **TCP 443**, and **TCP 22** (SSH).

---

## Step 2: Add GitHub Repository Secrets

In GitHub: **Settings → Secrets and variables → Actions → New repository secret**

| Secret Name | Required | Example |
| --- | --- | --- |
| `EC2_HOST` | Yes | `13.232.x.x` or `video.yourdomain.com` |
| `EC2_USER` | Yes | `ubuntu` |
| `EC2_SSH_KEY` | Yes | Full contents of your `.pem` / Ed25519 private key |
| `EC2_PORT` | No | `22` (default) |
| `EC2_APP_DIR` | No | `video-studio` (default, relative to `$HOME`) |

*(Tip: use a dedicated SSH deploy key rather than your personal key, and restrict `.pem` permissions on EC2 `~/.ssh/authorized_keys`.)*

---

## Step 3: Deploy & Rollback

- **Automatic deploy**: push to `main` (runs `test` → `deploy`).
- **Manual redeploy**: GitHub → **Actions → CI & Deploy Video Studio → Run workflow**.
- **Rollback on EC2**:
  ```bash
  cd ~/video-studio
  git checkout <previous-commit-sha>
  cd video_studio && ./deploy.sh
  ```
- **Database backup on EC2**:
  ```bash
  cd ~/video-studio/video_studio
  docker compose exec -T postgres pg_dump -U postgres video_studio > backup_$(date +%F).sql
  ```

> **Note:** Never commit `.env`, `.pem`, or `data/` files to Git. GitHub Actions leaves `video_studio/.env`, PostgreSQL volumes, Caddy TLS certs, and `data/` untouched across deploys.
