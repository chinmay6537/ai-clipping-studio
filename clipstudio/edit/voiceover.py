"""AI voiceover for the hook line.

Providers (voice.provider in config.yaml):
  edge  - Microsoft Edge TTS: free English + Hindi voices, needs internet
  tone  - a short beep instead of speech (tests only)
  none  - no voiceover

Generic narrator voices only - never a clone of a real person. Clips with a
voiceover get an AI-disclosure line from the writer module.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from ..core import ffmpeg
from ..core.config import Config


def synthesize(text: str, lang: str, cfg: Config, work_dir: Path) -> tuple[Path, float] | None:
    """Speaks `text` into a file inside `work_dir`. Returns (path, seconds),
    or None when there is no voiceover (provider 'none', or the TTS service
    could not be reached - the clip still gets made, and QA will notice)."""
    provider = cfg.get("voice.provider", "edge")
    if provider == "none" or not text.strip():
        return None
    if provider not in ("edge", "tone"):
        raise ValueError(f"Unknown voice.provider '{provider}' (use edge, tone or none)")
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        if provider == "tone":
            path = work_dir / "voice.wav"
            ffmpeg.run(["-f", "lavfi", "-i", "sine=f=660:d=1.5", str(path)])
        else:
            import edge_tts

            path = work_dir / "voice.mp3"
            voice = (cfg.get("voice.voices", {}) or {}).get(lang, "en-US-ChristopherNeural")
            asyncio.run(edge_tts.Communicate(text, voice, rate=cfg.get("voice.rate", "+8%")).save(str(path)))
        return path, ffmpeg.probe(str(path))["duration"]
    except Exception as e:                      # network down, service changed, etc.
        print(f"voiceover skipped: {e}")
        return None
