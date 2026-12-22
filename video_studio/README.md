# Video Studio (Local + AWS EC2)

Lightweight, **zero-AI-credit** video processing web app built on FastAPI, SQLite, FFmpeg, and a clean vanilla web UI. Designed to run locally for testing and deploy cleanly to a small AWS EC2 instance behind your domain with automatic HTTPS via Caddy.

## Features
- **Formats:** `9:16` (1080×1920), `16:9` (1920×1080), `1:1` (1080×1080), `4:5` (1080×1350), `Original`
- **Framing:** Center Fill (`crop`), Blur Background (`blur`), Clean Bars (`pad`)
- **Modes (0 AI Credits):**
  - `Auto Shorts` — silence-aware clipping via FFmpeg `silencedetect`
  - `Convert Full` — reframe/convert the entire video
  - `Custom Ranges` — exact timestamps (`0-30, 1:05-1:35`) with `-c copy` fast path when keeping original ratio & audio
- **Audio:** Optional `-14 LUFS` loudness normalization
- **Cost Safety:** Raw source deleted immediately after render, outputs auto-deleted after `RETENTION_HOURS` (default `24`), streaming disk uploads (low RAM), optional `ACCESS_TOKEN` gate.

## Run Locally
1. Ensure FFmpeg is installed:
   ```bash
   brew install ffmpeg
   ```
2. Start the server:
   ```bash
   chmod +x run_local.sh make_sample.sh
   ./run_local.sh
   ```
3. Open **http://127.0.0.1:8000** in your browser.
4. *(Optional)* Generate a quick 25s 1080p test video:
   ```bash
   ./make_sample.sh
   ```

## Deploy to AWS EC2 + Domain (Later)
1. Launch an Ubuntu 24.04 EC2 instance (`t4g.small` ARM64 recommended for lowest cost, 30 GB gp3 EBS) and attach an Elastic IP.
2. Open inbound **TCP 22** (your IP), **TCP 80**, and **TCP 443** in the Security Group.
3. Point your domain's DNS `A` record (`video.yourdomain.com`) to the Elastic IP.
4. Upload this folder to EC2 (exclude `.venv` and `data`):
   ```bash
   scp -r video_studio ubuntu@YOUR_EC2_IP:~/video_studio
   ```
5. SSH in, edit `.env`, and run:
   ```bash
   cd ~/video_studio
   cp .env.example .env
   nano .env   # Set DOMAIN and ACCESS_TOKEN
   chmod +x setup_ec2.sh && ./setup_ec2.sh
   ```
Caddy automatically obtains and renews the TLS certificate for your domain.
