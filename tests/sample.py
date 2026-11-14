"""Builds a tiny synthetic "stream" for offline testing: a 100-second test
video with one loud moment, a fake chat log that goes wild at that moment,
and a fake transcript. No real stream, no API keys, no Whisper needed.

The moment: speech from 45 s, a 2 s pause at 55 s (dead air to be cut),
a loud burst at 70-74 s, and chat exploding from 72 s.
"""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

BURST_START, BURST_END = 70.0, 74.0
DURATION = 100


_CACHE = Path(tempfile.gettempdir()) / "clipstudio-test-sample-v2"


def make_sample(folder: Path) -> dict:
    """Copies the sample into `folder` (generated once per machine, then
    reused - building the video every time made the test suite slow and
    filled the disk with copies)."""
    folder.mkdir(parents=True, exist_ok=True)
    if not (_CACHE / "done").exists():
        _CACHE.mkdir(parents=True, exist_ok=True)
        _build(_CACHE)
        (_CACHE / "done").write_text("ok")
    out = {}
    for key, name in (("video", "sample.mp4"), ("chat", "chat.jsonl"), ("words", "words.json")):
        shutil.copy2(_CACHE / name, folder / name)
        out[key] = folder / name
    return out


def _build(folder: Path) -> None:
    video, chat, words = folder / "sample.mp4", folder / "chat.jsonl", folder / "words.json"

    # Video: moving test pattern (small, so tests stay fast). Audio: a quiet tone that gets loud during the burst.
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=30:d={DURATION}",
        "-f", "lavfi", "-i", f"sine=f=330:sample_rate=44100:d={DURATION}",
        "-filter_complex",
        f"[1:a]volume=volume='if(between(t,{BURST_START},{BURST_END}),1.0,0.02)':eval=frame[a]",
        "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "32", "-g", "30",
        "-c:a", "aac", "-shortest", str(video)], check=True)

    # Chat: 2-3 regulars chatting normally, then 25 people reacting at once.
    rng = random.Random(7)
    rows = []
    for t in range(0, DURATION, 2):
        rows.append({"t": t + rng.random(), "user": f"regular{rng.randint(1, 3)}", "text": "nice driving"})
    reactions = ["LMAO", "NO WAY", "clip it", "OMG", "KEKW", "clip that", "lol what"]
    for k in range(25):
        rows.append({"t": 72 + rng.random() * 8, "user": f"viewer{k}", "text": rng.choice(reactions)})
    rows.sort(key=lambda r: r["t"])
    chat.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    # Transcript: steady speech 45-55 s, pause, speech 57-70 s, one word just before the burst.
    vocab = ["okay", "watch", "this", "jump", "cops", "everywhere", "go", "faster", "no", "way"]
    spoken, t = [], 45.0
    while t < 69.5:
        if 55.0 <= t < 57.0:           # the dead-air pause
            t = 57.0
        word = vocab[len(spoken) % len(vocab)]
        spoken.append({"start": round(t, 2), "end": round(t + 0.28, 2), "text": word})
        t += 0.35
    spoken.append({"start": 71.2, "end": 71.6, "text": "what"})
    words.write_text(json.dumps(spoken), encoding="utf-8")
