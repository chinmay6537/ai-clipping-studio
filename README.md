# AI Clipping Studio

Watches livestreams - any game, Just Chatting, IRL - finds the moments people will watch to the
end, edits them into 9:16 Shorts / Reels / TikToks with hooks, captions, AI voice and meme edits,
and queues them for your approval. Built for clip channels and paid clipping campaigns, with
account-safety rules built in (nothing posts without your approval).

Each stream is handled with the profile of the game it is playing: games with their own profile
(GTA 6, GTA V, VALORANT in `profiles/`) use it, every other stream uses the general profile with
its real game name. Discovery finds the biggest live streams in any category (or the categories
you list).

**Status:** works end to end; the Claude-powered steps need your own API key (see the setup guide).
- **Live:** records several Twitch / Kick / YouTube Live streams at once, reads Twitch chat
  anonymously, detects moments and clips them in the background.
- **Create clips** (dashboard's first tab): upload a video or a recorded livestream, or paste a
  YouTube / Twitch / Kick link, pick the caption language and how many clips, and the studio does the
  rest - transcribes it, finds the best moments from what is said *and* from loud / hype spikes, cuts
  them to 9:16 with captions and a hook, and gives you previews and downloads (one by one or a zip).
  A live-stream link is handed to the watcher, which clips it as moments happen.
- **VODs:** any link yt-dlp understands, processed audio-first.
- **Review dashboard** (laptop + phone): watch once, approve / reject, swap hooks, quick fixes,
  export packs with ready-to-paste captions per platform, campaign briefs, stream health.
- **Scheduler:** approving gives each platform a posting slot that respects daily caps, spacing,
  best posting windows, warm-up for new accounts and paused accounts (the **Post queue** tab).
- **TikTok drafts / Instagram Reels routes** (optional, off until each platform approves your app): due
  TikTok clips land in your TikTok drafts (add a sound, post); Reels publish at their slot.
- **YouTube API route** (optional, off until your Google project passes YouTube's API audit): approved
  clips upload automatically and go public at their scheduled slot, with YouTube's AI label on
  AI-voice clips. Until then, YouTube is posted by hand like the other platforms.
- **Telegram bot** (optional): new clips arrive on your phone with Approve / Reject / Hook buttons;
  due posts arrive as video + caption, and replying with the post link marks them posted.
- **Insights + learning loop:** enter each post's numbers; see what retains best by hook type,
  streamer, moment, length, voice and posting time; one click applies the suggested setting changes
  (saved in `data/learned.yaml`, delete it to undo).
- **Focus layout:** a bigger crop of the gameplay that follows the action (motion tracking),
  available in quick fix as "Follow the action" or as the default via `edit.auto_layout_without_facecam`.
- **Variety engine:** each account set has its own caption font, colours and hook box style
  (`styles:` in `config.yaml`), with small per-clip variation so channels never look templated.
- **Any livestream:** a general profile for every game and non-game category, plus per-game profiles
  in `profiles/` picked automatically from what each stream is playing; `--profile valorant` limits
  the studio to one game. Adding a game profile = one YAML file.
- **Meme edits:** speed ramp into the payoff, freeze frame + impact sound on it, camera shake, emoji pop, whoosh/rewind
  sounds (sounds are generated, so they are royalty-free; emoji are Noto Emoji, Apache 2.0).

Every source goes through the same stages: detect -> AI select -> story cut -> hook + AI voice ->
captions, layout, punch-ins -> 9:16 render -> QA (technical, originality, campaign rules) ->
AI critic (scores the finished clip, one automatic re-edit, safety check) -> review.

Old video files are cleaned up automatically (every 30 minutes while watching, or
`python -m clipstudio cleanup`); nothing a clip in review still needs is ever deleted.

Guides: [docs/SETUP.md](docs/SETUP.md) (keys, first run, phone access),
[docs/PLAYBOOK.md](docs/PLAYBOOK.md) (daily routine, posting rules) and
[docs/VPS.md](docs/VPS.md) (running 24/7 on an Ubuntu server with Docker or systemd + Tailscale).

## Setup (macOS)

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then add your keys (see comments inside)
```

You also need `ffmpeg` and `yt-dlp` on your PATH (`brew install ffmpeg yt-dlp`); `streamlink`
comes with `requirements.txt`.

Without an `ANTHROPIC_API_KEY` the studio uses offline heuristics instead of Claude,
so everything runs, but clip choice is much less smart.

## Try it

```bash
# Run all tests (synthetic sample video and a fake chat server; no keys, streams or internet needed)
.venv/bin/python -m pytest -q

# Check keys, tools and settings first (says how to fix anything missing)
.venv/bin/python -m clipstudio doctor

# Normal use: watcher + review dashboard (prints a link for the laptop and one for your phone)
.venv/bin/python -m clipstudio run

# Or separately: the watcher alone (with Twitch keys in .env it also finds GTA streams by itself)...
.venv/bin/python -m clipstudio watch --url https://www.twitch.tv/somestreamer
# ...and the dashboard alone
.venv/bin/python -m clipstudio dashboard

# While `watch` runs, paste more links from a second terminal (live or VOD):
.venv/bin/python -m clipstudio add https://kick.com/someone --language hinglish

# Easiest: open the dashboard, Create tab -> drop a video or paste a link -> download the clips
.venv/bin/python -m clipstudio dashboard

# Make clips from a VOD / past broadcast right now (a time range keeps downloads small)
.venv/bin/python -m clipstudio vod https://www.twitch.tv/videos/1234567890 --start 1:00:00 --end 1:45:00

# Make clips from a video file on disk
.venv/bin/python -m clipstudio offline --video my_vod.mp4 --chat chat.jsonl --channel streamername
```

- `--language hinglish` writes hook and voice in Hinglish (default `en`). Discovered Twitch streams
  get their language from the stream (`watch.language_map` in `config.yaml`).
- Finished clips land in `out/clips/`; every candidate moment is stored in `data/studio.db`;
  live status of every stream is in `data/health.json`.
- Without `--words`, speech is transcribed by local Whisper (the first run downloads a ~1.6 GB model).
- Chat is read for Twitch only so far. Kick and YouTube Live streams are clipped from audio spikes
  alone until their chat readers arrive (Phase 2). VOD chat replay is not read yet either.

## Where things live

| Folder | What it does |
|---|---|
| `config.yaml` | Every setting, with comments |
| `profiles/` | One YAML per game (hype words, moment types, categories, hook/emoji mapping) |
| `clipstudio/core/` | Config, SQLite, ffmpeg helpers, AI and transcription providers |
| `clipstudio/inputs/` | Pasted links, Twitch discovery, audio-first VOD processing |
| `clipstudio/watch/` | Rolling recorder, Twitch chat reader, per-stream watcher, the live manager |
| `clipstudio/detect/` | Chat spikes, audio spikes, viewer clips, candidate scoring, two-pass AI selection |
| `clipstudio/story/` | Retention cut: dead-air removal, no tail, payoff timing, cold open |
| `hooks/library.yaml` | 309 hook templates (English + Hinglish) |
| `clipstudio/hooks/` | Picks 3 archetypes per clip, AI fills them from clip facts, rotation memory |
| `clipstudio/edit/` | Captions and hook box (Pillow), layouts, punch-ins, meme edits, sound effects, voiceover, the ffmpeg render |
| `assets/emoji/` | Noto Emoji images used for emoji pops |
| `clipstudio/qa/` | Technical checks, originality checklist, AI critic + safety check |
| `clipstudio/analytics/` | Reports from your post stats and the learning loop |
| `clipstudio/maintenance.py` | Disk cleanup |
| `clipstudio/review.py` | Approve / reject / mark posted rules, shared by the dashboard and the bot |
| `clipstudio/notify/` | Telegram bot |
| `clipstudio/writer/` | Title, caption, hashtags, pinned question; final text per platform |
| `clipstudio/campaigns/` | Campaign briefs: auto-tagging, length rules, rejection checks |
| `clipstudio/publish/` | Export packs (video + captions + checklist, zipped) and the posting scheduler |
| `clipstudio/dashboard/` | Review dashboard (FastAPI + one plain HTML/JS page) |
| `docs/` | Setup guide, daily playbook, VPS guide |
| `Dockerfile`, `docker-compose.yml`, `deploy/` | Running on a Linux server |
| `tests/` | Unit tests + offline end-to-end test |
| `tools/make_txt_copies.py` | Writes a `.txt` copy of every code file into `txt_copies/` |

Parts adapted from [OpenShorts](https://github.com/mutonby/openshorts) (MIT) - see `NOTICE`.
