# Always-On Ubuntu VPS Video Automation (`agy` + FFmpeg + Cron)

Drop a long-form video into `incoming/`. Every **10 minutes**, cron wakes up, runs **Antigravity CLI (`agy`)** in headless mode, automatically cuts **9:16 vertical Shorts (`1080x1920`)** into `shorts/`, writes a summary, and moves the finished source file to `processed/`.

## Folder Structure

```text
vps_folder/
├── setup.sh           # One-command Ubuntu installer (ffmpeg, python3, agy CLI, 10-min cron)
├── run_job.sh         # Cron runner (flock lock + checks incoming/ + calls agy headless)
├── cut_shorts.py      # Zero-dependency Python + FFmpeg 9:16 vertical Shorts cutter
├── agy_prompt.txt     # Prompt executed by `agy -p` every 10 minutes
├── make_demo_video.sh # Generates a 90s 1080p test video in incoming/ for fast filming
├── incoming/          # Drop raw long videos here (.mp4, .mov, .mkv, .webm)
├── shorts/            # Auto-generated 1080x1920 vertical Shorts + summary.md appear here
├── processed/         # Original videos are moved here automatically once finished
└── logs/              # cron.log (great for `tail -f` on camera)
```

---

## 1. Upload to Your Ubuntu VPS (from Windows PowerShell)

```powershell
scp -r "$env:USERPROFILE\Downloads\vps_folder" root@YOUR_VPS_IP:~/vps_folder
```

*(Or drag-and-drop `vps_folder` via Hostinger's File Manager / SFTP.)*

---

## 2. One-Time Setup on Ubuntu VPS

SSH into your VPS:

```bash
ssh root@YOUR_VPS_IP
```

Run the installer (installs `ffmpeg`, `python3`, `agy`, fixes line endings, and registers the 10-minute cron):

```bash
cd ~/vps_folder
sed -i 's/\r$//' setup.sh && chmod +x setup.sh && ./setup.sh
```

Sign into Antigravity CLI once (required so headless cron runs have cached credentials):

```bash
agy
# Follow the login prompt, then type /exit (or Ctrl+D twice)
```

---

## 3. Exact Commands to Show on Camera (Fast Live Demo)

### Shot 1 — Show the VPS specs & folder layout
```bash
lscpu | grep -E "Model name|CPU\(s\):" && free -h
tree ~/vps_folder
```

### Shot 2 — Show the 10-minute cron schedule is live
```bash
crontab -l
```
*(Shows `*/10 * * * * /root/vps_folder/run_job.sh >> /root/vps_folder/logs/cron.log 2>&1`)*

### Shot 3 — Drop a video into `incoming/`
Upload a real video from your laptop:
```powershell
scp "C:\path\to\long_video.mp4" root@YOUR_VPS_IP:~/vps_folder/incoming/
```
*(Or generate a 90s 1080p test clip right on the VPS in 5 seconds:)*
```bash
~/vps_folder/make_demo_video.sh
```

### Shot 4 — Trigger immediately (don't wait 10 mins while filming!) & watch it work
```bash
~/vps_folder/run_job.sh
```
*(Or if you let cron trigger naturally, watch live logs with:)*
```bash
tail -f ~/vps_folder/logs/cron.log
```

### Shot 5 — Show the result (`incoming/` empty -> `processed/` has original -> `shorts/` has vertical clips)
```bash
tree ~/vps_folder/incoming ~/vps_folder/shorts ~/vps_folder/processed
cat ~/vps_folder/shorts/*/summary.md
```

### Shot 6 — Download the finished Shorts back to your laptop
```powershell
scp -r root@YOUR_VPS_IP:~/vps_folder/shorts "$env:USERPROFILE\Downloads\vps_shorts"
```

---

## Bonus: Useful Flags & Troubleshooting

* **Force FFmpeg-only mode (no AI tokens):**
  ```bash
  MODE=direct ~/vps_folder/run_job.sh
  ```
* **Change cron frequency (e.g., every 1 minute for a real-time cron shot):**
  ```bash
  crontab -e
  # Change */10 * * * * to * * * * *
  ```
* **Remove the cron job after filming:**
  ```bash
  crontab -l | grep -v "agy-vps-shorts-pipeline" | crontab -
  ```
