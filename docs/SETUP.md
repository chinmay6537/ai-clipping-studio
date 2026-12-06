# Setup guide (macOS)

About 20 minutes. You need a Mac with Apple Silicon (M1 or newer) and Homebrew.

## 1. Install the tools

```bash
brew install ffmpeg yt-dlp python@3.13
cd ~/ai-clipping-studio
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Check it works (builds a test video, needs no keys or internet):

```bash
.venv/bin/python -m pytest -q
```

## 2. Claude API key (needed for smart clip choice, hooks and captions)

1. Go to **console.anthropic.com** and sign in.
2. **Billing**: add a small amount of credit (USD 5 lasts a long time at this budget).
3. **API keys** -> **Create key** -> name it `clipping-studio` -> copy it.
4. Open `.env` and paste it after `ANTHROPIC_API_KEY=`.

Spending is capped by `llm.daily_cap_usd` in `config.yaml` (default USD 0.50/day). When the cap is hit,
the expensive model is swapped for the cheap one for the rest of the day; clips still get made. The
dashboard header shows today's spend.

Without a key everything still runs on simple offline rules, but those cannot judge whether a moment
is actually good.

## 3. Twitch app (needed for auto-discovery and viewer clips)

Watching a stream link you paste and reading its chat work **without** this.

1. Twitch requires two-factor authentication before you can register an app: turn it on under
   **Settings -> Security and Privacy** on twitch.tv.
2. Go to **dev.twitch.tv/console** -> **Register Your Application**.
3. Name: anything unique (e.g. `yourname-clip-studio`). OAuth Redirect URL: `http://localhost`.
   Category: **Application Integration**. Client type: **Confidential**. Create.
4. Click **Manage** on the new app. Copy the **Client ID**, then click **New Secret** and copy it.
5. Paste both into `.env` (`TWITCH_CLIENT_ID=`, `TWITCH_CLIENT_SECRET=`).

The app only reads public data (live streams, clips). It never posts or logs in as you.

## 4. Optional: Groq (cloud Whisper)

Not needed on a Mac: speech is transcribed locally for free. Only if you later run on a Linux server:
create a key at **console.groq.com**, put it in `GROQ_API_KEY=`, and set `transcribe.provider: groq`.

## 5. Check everything, then first run

```bash
.venv/bin/python -m clipstudio doctor
```

It tests every key, tool and setting and tells you how to fix anything marked FAIL or WARN (the same
check is behind **Run setup check** on the dashboard's Streams tab). Then start the studio:

```bash
.venv/bin/python -m clipstudio run
```

It prints two links: one for this computer and one for your phone (same Wi-Fi). Open the phone link
once; it remembers you for 30 days. The token in the link is what keeps other people on your Wi-Fi out,
so don't share it.

- The first clip downloads the Whisper model (~1.6 GB) - the first transcription takes a few minutes.
- By default the studio clips any livestream: discovery takes the biggest live streams in every
  category (set `watch.categories` in `config.yaml` to a list of games to narrow it), and each stream
  uses its own game's profile. `--profile valorant` (or `gta6`, `gta5`) limits it to one game.
- **Make clips from one video:** the **Create** tab. Drop a video file (up to 4 GB, `create.max_upload_gb`)
  or paste a YouTube / Twitch / Kick link, choose the caption language and how many clips, and watch
  the progress bar: downloading -> listening -> finding moments -> editing. Finished clips play right
  there with **Download** buttons (and **Download all** as a zip); they are also in **Review** for
  hook swaps, fixes and the posting queue. "Find moments by": *Auto* uses both what is said and loud
  moments, *What's said* suits podcasts and talking videos, *Loud moments* suits gaming and reactions.
  Jobs run one at a time in the background; closing the browser tab doesn't stop them.
- Add a stream by hand: **Streams** tab -> paste the link. VODs work the same way (add a time range to
  keep downloads small).

## 6. Add your accounts

In the dashboard **Accounts** tab, add each account you created (one per platform per language).
Tick "brand-new account" for fresh accounts: they get 1 post a day for the first 10 days. If a platform
ever warns or limits an account, press **Pause** right away: its scheduled posts are held, and new
approvals skip it until you resume (held posts then get new times).

## 7. Optional: Telegram bot (review and post from your phone)

1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username ending in `bot`.
2. Copy the token it gives you into `.env` after `TELEGRAM_BOT_TOKEN=`.
3. Start the studio (`run`). Open your new bot in Telegram and send:
   `/start <dashboard token>` - the token is the part after `?token=` in the dashboard link.
4. Done: new clips arrive as videos with **Approve / Reject / Hook 1-3** buttons. When a post is due you
   get the video (save it to your gallery) plus the caption; reply to that message with the post link
   once it is live. `/queue` shows what is waiting.

The bot only answers the chat that paired with the dashboard token and ignores everyone else.

## 8. Optional, later: automatic YouTube uploads

Until this is set up, you post YouTube Shorts by hand from the Post queue, which works fine. The API
route uploads each approved clip right away as private with YouTube's own scheduled publish time, so
it goes live at its slot even if your laptop is asleep.

1. **console.cloud.google.com** -> create a project -> **APIs & Services -> Library** -> enable
   **YouTube Data API v3**.
2. **OAuth consent screen**: External, fill in the app name, add your own Google account as a test user.
3. **Credentials -> Create credentials -> OAuth client ID -> Desktop app**. Download the JSON and save it
   as `data/youtube/client_secret.json`.
4. Connect each channel (a browser window opens; pick the Google account that owns that channel):
   ```bash
   .venv/bin/python -m clipstudio youtube-login --language en
   ```
   (and again with `--language hinglish` for the Hindi channel).
5. **Apply for the API audit** (Google's "YouTube API Services - Audit and Quota Extension" form). Until
   Google approves it, every API upload is locked to private permanently, so the studio refuses to upload.
6. After approval, set in `config.yaml`: `publish.youtube.mode: api` and `publish.youtube.audited: true`.

Notes: while the consent screen is in "Testing" mode, Google expires the login after about 7 days - run
`youtube-login` again if uploads start failing with a login error. A failed upload never loses the post:
it stays in the Post queue with the reason, for you to post by hand. AI-voice clips are uploaded with
YouTube's "altered or synthetic content" flag switched on.

The same login also lets the studio read your Shorts' numbers (views, likes, comments, shares, average %
viewed) every 6 hours for the Insights tab - this works even in export mode, for Shorts you posted by
hand, as long as you pasted the post link. Connect the channels with `youtube-login` just for this if
you like (only steps 1-4 are needed).

## 8b. Optional, later: TikTok drafts and Instagram Reels routes

Both are off until the platform approves your developer app; until then you post from the Post queue.
Neither has been tried against the real APIs yet - test with one clip first.

**TikTok drafts** (the safest automation: clips land in your TikTok drafts, you add a sound and post):
1. developers.tiktok.com -> create an app -> add **Login Kit** and the **Content Posting API**, request the
   `video.upload` scope, register a redirect URI (any https page you control is fine).
2. Put `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_REDIRECT_URI` in `.env`.
3. Once approved: `.venv/bin/python -m clipstudio tiktok-login --language en` (open the link, approve,
   paste back the address you were sent to). Repeat for `hinglish`.
4. Set `publish.tiktok.mode: drafts`. When a TikTok post is due, it goes to your drafts and the Post queue
   says so; paste the link after you post.

**Instagram Reels** (publishes at the slot; the studio must be running then):
1. Instagram professional account linked to a Facebook Page; a Meta app (developers.facebook.com) with
   Instagram API access and `instagram_content_publish` approved.
2. Generate a long-lived access token and find the Instagram user id; put them in `.env` as
   `INSTAGRAM_TOKEN_EN` / `INSTAGRAM_USER_ID_EN` (and the `HINGLISH` pair).
3. Set `publish.instagram.mode: api`. Long-lived tokens last about 60 days - renew them before they expire.

A failed upload on either route never loses the post: it stays in the Post queue with the reason.

## 9. Things to know

| | |
|---|---|
| Disk | Each watched stream keeps ~10 minutes of video (~250 MB). Old windows, VOD downloads, rejected clips and export packs are deleted automatically (ages under `storage:` in `config.yaml`). Run `python -m clipstudio cleanup --dry-run` to see what would go. The watcher stops adding streams below 3 GB free; the dashboard header shows free space. |
| AI critic | With a Claude key, every finished clip is scored (hook, first second, payoff, pacing, polish). Below 7/10 it is re-edited once, then dropped; anything unsafe is blocked. Both appear in the **Dropped** tab - you can send a dropped clip back to review. Each critique costs about one US cent. |
| Hindi captions | Whisper writes Hindi speech in Devanagari; captions convert it to Roman Hinglish ("bhai kya ho gaya") using the cheap AI model, or simple rules without a key. For Devanagari captions instead, `brew install libraqm` and set `edit.captions.hindi_script: devanagari`. For good Hindi transcription keep the default large Whisper model - small models produce garbage for Hindi (the studio drops obvious hallucinations). |
| Laptop sleep | Recording stops if the Mac sleeps. Keep it plugged in and run `caffeinate -i` in another terminal while watching. |
| Where things are | Clips: `out/clips/`. Export packs: `out/export/<date>/`. Database: `data/studio.db`. Stream status: `data/health.json`. |
| Logs | Everything prints in the terminal running `run`. A stream's recorder errors are in `data/buffers/<stream>/s000/recorder.log`. |

## Troubleshooting

- **"Locked" in the browser** - open the exact link printed in the terminal (it has `?token=`).
- **Phone can't open the dashboard** - both devices must be on the same Wi-Fi; allow incoming connections
  for Python if macOS asks; some guest/office networks block device-to-device traffic.
- **A stream shows "ended" immediately** - the streamer is offline, or the link is wrong.
- **Chat shows "—"** - Kick and YouTube chat are not read yet (audio-only detection for those). Kick's
  official chat API only delivers messages to a public web address (webhooks), which needs a server -
  it comes with the VPS move.
- **No clips for a long time** - quiet streams produce no moments, which is correct. To check the
  pipeline works, lower `detect.threshold` in `config.yaml` temporarily.
