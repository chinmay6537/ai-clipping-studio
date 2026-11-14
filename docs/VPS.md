# Moving the studio to a VPS (Ubuntu)

Why: a server records 24/7, never sleeps, has fast internet, and frees your laptop. You review from
your phone exactly as before.

**Untested so far:** these files were written on a Mac without Docker. Do the first VPS setup with
some time to spare (not on launch day), and keep the laptop setup as a fallback until it works.

## 1. Pick a server

- 4 vCPU, 8 GB RAM, 80 GB+ disk, Ubuntu 24.04. ARM or x86 both work.
- Rough guide: a Hetzner CAX21 (ARM) or CX32-class server is around USD 8-12 a month - check the
  current price; it fits the Rs 600-900 VPS budget.
- 3 streams at 720p use about 10 Mbit/s down; any VPS has plenty.

## 2. First login and a non-root user

```bash
ssh root@YOUR_SERVER_IP
adduser studio && usermod -aG sudo studio
```

From now on log in as `studio`.

## 3. Copy the project

From your Mac (keeps your data out; the server starts fresh):

```bash
rsync -av --exclude .venv --exclude data --exclude out --exclude txt_copies ~/ai-clipping-studio/ studio@YOUR_SERVER_IP:~/ai-clipping-studio/
```

Then on the server create `~/ai-clipping-studio/.env` with your keys (same as on the Mac) **plus**
`GROQ_API_KEY=...` - the server has no Apple GPU, so speech-to-text uses Groq's cloud Whisper
(about USD 0.04 per hour of audio; only candidate moments are transcribed).

## 4a. Run it with Docker (recommended)

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker studio   # then log out and back in
cd ~/ai-clipping-studio
docker compose up -d --build
docker compose logs -f           # Ctrl+C stops watching the logs, not the studio
```

It restarts by itself after a crash or a reboot. Update later with `rsync` again, then
`docker compose up -d --build`.

## 4b. Or without Docker (systemd)

```bash
sudo apt update && sudo apt install -y python3.13 python3.13-venv ffmpeg fonts-dejavu-core fonts-liberation
cd ~/ai-clipping-studio
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

In `config.yaml` set `dashboard.host: 127.0.0.1` (Tailscale exposes it safely - next step). Then:

```bash
sudo cp deploy/clipstudio.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now clipstudio
journalctl -u clipstudio -f
```

## 5. Reach the dashboard from your phone with Tailscale

The dashboard is never opened to the whole internet. Tailscale makes a private network between your
server, laptop and phone.

1. Create a free account at tailscale.com and install the Tailscale app on your phone and laptop.
2. On the server:
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   sudo tailscale serve --bg 8765
   ```
3. `tailscale serve status` shows an `https://<server-name>.<tailnet>.ts.net` address. Open it on your
   phone with `?token=<dashboard token>` at the end (the token is in `data/dashboard_token`, or
   printed in the logs at start-up).

The Telegram bot works on the server with no extra setup.

## 6. What changes on a server

| | Laptop | VPS |
|---|---|---|
| Speech-to-text | local Whisper (free) | Groq cloud Whisper (`GROQ_API_KEY`) |
| Video encoding | Apple hardware encoder | libx264 (CPU); about 30-60 s per clip on 4 vCPUs |
| Fonts | macOS fonts per style preset | DejaVu / Liberation (the presets fall back automatically) |
| Running hours | while the laptop is awake | 24/7 |
| Kick chat (later) | not possible | possible: Kick's official chat needs a public webhook address, which a server can have |

## 7. Backups

The only file you can't recreate is the database. Copy it to your Mac now and then:

```bash
rsync -av studio@YOUR_SERVER_IP:~/ai-clipping-studio/data/studio.db ~/clipstudio-backup-$(date +%F).db
```

Videos are cleaned up automatically (see `storage:` in `config.yaml`).
