# AI Clipping Studio

Watches game streams, finds the moments people will watch to the end, edits them
into 9:16 clips, and queues them for your approval. GTA 6 is the first game profile.

**Status: Phase 1, day 3 of 4.** Working end to end:
- **Live:** records several Twitch / Kick / YouTube Live streams at once (rolling buffer), reads
  Twitch chat anonymously, detects moments, and clips them in the background.
- **VODs:** any link yt-dlp understands, processed audio-first (only ~45 s of video per shortlisted moment).
- **Files:** video on disk + optional chat log.

Every source goes through the same stages: detect -> AI select -> story cut -> hook + AI voice ->
captions, layout, punch-ins -> 9:16 render -> QA (technical + originality checklist).
Still to come this phase: review dashboard and export packs (day 4).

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

# Watch live streams. With Twitch keys in .env it also finds GTA streams by itself.
.venv/bin/python -m clipstudio watch --url https://www.twitch.tv/somestreamer

# While `watch` runs, paste more links from a second terminal (live or VOD):
.venv/bin/python -m clipstudio add https://kick.com/someone --language hinglish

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
| `profiles/` | One YAML per game (hype words, moment types, categories) |
| `clipstudio/core/` | Config, SQLite, ffmpeg helpers, AI and transcription providers |
| `clipstudio/inputs/` | Pasted links, Twitch discovery, audio-first VOD processing |
| `clipstudio/watch/` | Rolling recorder, Twitch chat reader, per-stream watcher, the live manager |
| `clipstudio/detect/` | Chat spikes, audio spikes, viewer clips, candidate scoring, two-pass AI selection |
| `clipstudio/story/` | Retention cut: dead-air removal, no tail, payoff timing, cold open |
| `hooks/library.yaml` | 100 hook templates (English + Hinglish) |
| `clipstudio/hooks/` | Picks 3 archetypes per clip, AI fills them from clip facts, rotation memory |
| `clipstudio/edit/` | Captions and hook box (Pillow), layouts, punch-ins, voiceover, the ffmpeg render |
| `clipstudio/qa/` | Technical checks on the file + the originality checklist |
| `tests/` | Unit tests + offline end-to-end test |
| `tools/make_txt_copies.py` | Writes a `.txt` copy of every code file into `txt_copies/` |

Parts adapted from [OpenShorts](https://github.com/mutonby/openshorts) (MIT) - see `NOTICE`.
