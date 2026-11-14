"""Audio-spike detection: how loud is the stream compared with its own
recent normal? A scream, an explosion or sudden laughter shows up here even
when nobody says a word (which a transcript would miss).
"""
from __future__ import annotations

import math

import numpy as np

from ..core import ffmpeg
from .chat_spike import rolling_z

SAMPLE_RATE = 8000   # plenty for measuring loudness, and tiny to decode


def loudness_series(path: str, bucket: float, start: float | None = None,
                    end: float | None = None) -> list[float]:
    """Returns loudness in dB for each `bucket` seconds of the file.
    ffmpeg decodes the audio to raw numbers; numpy does the maths."""
    args = []
    if start is not None:
        args += ["-ss", f"{start:.3f}"]
    if end is not None and start is not None:
        args += ["-t", f"{end - start:.3f}"]
    args += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    raw = ffmpeg.run(args, capture_stdout=True)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    per_bucket = int(SAMPLE_RATE * bucket)
    series = []
    for i in range(0, len(samples), per_bucket):
        chunk = samples[i:i + per_bucket]
        if len(chunk) < per_bucket // 4:      # ignore a tiny leftover at the end
            break
        rms = math.sqrt(float(np.mean(chunk ** 2)))
        series.append(20 * math.log10(rms + 1e-6))
    return series


def audio_scores(db_series: list[float], baseline_buckets: int, min_buckets: int,
                 min_std_db: float) -> list[float]:
    """z-score of loudness against the stream's recent baseline."""
    return rolling_z(db_series, baseline_buckets, min_buckets, min_std_db)
