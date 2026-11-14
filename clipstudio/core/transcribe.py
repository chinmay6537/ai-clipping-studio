"""Speech-to-text with word timings. Three interchangeable providers:

  mlx   - Whisper running locally on Apple Silicon (free)
  groq  - Groq's cloud Whisper (cheap, needs GROQ_API_KEY)
  file  - reads words from a JSON file (tests and offline runs)

Only candidate windows are transcribed, never whole streams - that is what
keeps transcription cost near zero.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from . import ffmpeg
from .config import Config
from .models import Word


def extract_audio(video: str, start: float, end: float, out_path: str) -> str:
    """Cuts [start, end] of the video's audio into a small mono 16 kHz file
    (the format Whisper wants)."""
    ffmpeg.run(["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(video),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "flac", out_path])
    return out_path


class FileTranscriber:
    """Reads a JSON list like [{"start": 1.2, "end": 1.5, "text": "bro"}, ...]
    with times measured from the start of the whole video."""

    def __init__(self, json_path: str | Path):
        raw = json.loads(Path(json_path).read_text(encoding="utf-8"))
        self.words = [Word(float(w["start"]), float(w["end"]), str(w["text"])) for w in raw]

    def transcribe(self, video: str, start: float, end: float, language: str | None = None) -> list[Word]:
        return [w for w in self.words if w.end > start and w.start < end]


class MlxWhisperTranscriber:
    """Local Whisper via mlx-whisper (Apple Silicon only). The model is
    downloaded once on first use (about 1.6 GB for large-v3-turbo)."""

    def __init__(self, cfg: Config):
        self.model = cfg.get("transcribe.mlx_model", "mlx-community/whisper-large-v3-turbo")

    def transcribe(self, video: str, start: float, end: float, language: str | None = None) -> list[Word]:
        import mlx_whisper

        with tempfile.TemporaryDirectory() as tmp:
            audio = extract_audio(video, start, end, os.path.join(tmp, "window.flac"))
            result = mlx_whisper.transcribe(audio, path_or_hf_repo=self.model,
                                            word_timestamps=True, language=language)
        words = []
        for segment in result.get("segments", []):
            for w in segment.get("words", []):
                text = w["word"].strip()
                if text:
                    # Whisper times are relative to the window; shift to video time.
                    words.append(Word(start + float(w["start"]), start + float(w["end"]), text))
        return words


class GroqTranscriber:
    """Groq's hosted Whisper (OpenAI-compatible endpoint)."""

    URL = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(self, cfg: Config):
        self.model = cfg.get("transcribe.groq_model", "whisper-large-v3-turbo")
        self.key = os.environ.get("GROQ_API_KEY", "")
        if not self.key:
            raise RuntimeError("transcribe.provider is 'groq' but GROQ_API_KEY is not set in .env")

    def transcribe(self, video: str, start: float, end: float, language: str | None = None) -> list[Word]:
        import httpx

        with tempfile.TemporaryDirectory() as tmp:
            audio = extract_audio(video, start, end, os.path.join(tmp, "window.flac"))
            data = {"model": self.model, "response_format": "verbose_json",
                    "timestamp_granularities[]": "word"}
            if language:
                data["language"] = language
            with open(audio, "rb") as f:
                resp = httpx.post(self.URL, headers={"Authorization": f"Bearer {self.key}"},
                                  data=data, files={"file": ("window.flac", f, "audio/flac")}, timeout=120)
        resp.raise_for_status()
        return [Word(start + float(w["start"]), start + float(w["end"]), str(w["word"]).strip())
                for w in resp.json().get("words", []) if str(w.get("word", "")).strip()]


def make_transcriber(cfg: Config, words_file: str | Path | None = None):
    """Picks the transcriber named in config.yaml. Passing `words_file`
    forces the file provider (used by offline runs and tests)."""
    if words_file:
        return FileTranscriber(words_file)
    choice = cfg.get("transcribe.provider", "auto")
    if choice == "auto":
        choice = auto_provider()
    if choice == "groq":
        return GroqTranscriber(cfg)
    if choice == "mlx":
        return MlxWhisperTranscriber(cfg)
    raise RuntimeError(f"Unknown transcribe.provider '{choice}' (use auto, mlx, groq or file)")


def auto_provider() -> str:
    """Local Whisper on an Apple Silicon Mac (free); Groq's cloud Whisper
    anywhere else (a Linux VPS has no Apple GPU)."""
    import platform

    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return "mlx"
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    raise RuntimeError("no transcriber available here: set GROQ_API_KEY in .env (Linux / VPS needs cloud Whisper)")
