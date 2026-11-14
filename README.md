# AI Clipping Studio

Watches game streams, finds the moments people will watch to the end, edits them
into 9:16 clips, and queues them for your approval. GTA 6 is the first game profile.

**Status: Phase 1, day 2 of 4.** The offline pipeline works end to end:
video file (+ chat log) -> detect -> AI select -> story cut -> hook + AI voice -> captions,
layout, punch-ins -> 9:16 render -> QA (technical + originality checklist).
Still to come this phase: live Twitch watching (day 3), review dashboard and export packs (day 4).

## Setup (macOS)

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then add your keys (see comments inside)
```

You also need `ffmpeg` on your PATH (`brew install ffmpeg`).

Without an `ANTHROPIC_API_KEY` the studio uses offline heuristics instead of Claude,
so everything runs, but clip choice is much less smart.

## Try it

```bash
# Run all tests (builds a synthetic sample video; no keys or streams needed)
.venv/bin/python -m pytest -q

# Make clips from a video file
.venv/bin/python -m clipstudio offline --video my_vod.mp4 --chat chat.jsonl --channel streamername
```

- `--language hinglish` writes the hook and voice in Hinglish (default `en`).
- `--chat` is optional: one JSON object per line, `{"t": 52.3, "user": "name", "text": "NO WAY"}`.
- Without `--words`, speech is transcribed by local Whisper (the first run downloads a ~1.6 GB model).
- Finished clips land in `out/clips/`; every candidate moment is stored in `data/studio.db`.

## Where things live

| Folder | What it does |
|---|---|
| `config.yaml` | Every setting, with comments |
| `profiles/` | One YAML per game (hype words, moment types, categories) |
| `clipstudio/core/` | Config, SQLite, ffmpeg helpers, AI and transcription providers |
| `clipstudio/detect/` | Chat spikes, audio spikes, candidate scoring, two-pass AI selection |
| `clipstudio/story/` | Retention cut: dead-air removal, no tail, payoff timing, cold open |
| `hooks/library.yaml` | 100 hook templates (English + Hinglish) |
| `clipstudio/hooks/` | Picks 3 archetypes per clip, AI fills them from clip facts, rotation memory |
| `clipstudio/edit/` | Captions and hook box (Pillow), layouts, punch-ins, voiceover, the ffmpeg render |
| `clipstudio/qa/` | Technical checks on the file + the originality checklist |
| `tests/` | Unit tests + offline end-to-end test |
| `tools/make_txt_copies.py` | Writes a `.txt` copy of every code file into `txt_copies/` |

Parts adapted from [OpenShorts](https://github.com/mutonby/openshorts) (MIT) - see `NOTICE`.
