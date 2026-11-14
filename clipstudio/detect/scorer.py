"""Combines the separate signals (chat, audio, viewer clips) into one score
per bucket, then picks the candidate windows.
"""
from __future__ import annotations

from ..core.config import Config
from ..core.models import Candidate


def combine(chat: list[float], audio: list[float], clip_heat: list[float] | None, cfg: Config) -> list[float]:
    """Weighted sum of the signals. Negative values (quieter than normal)
    count as zero - only spikes add to the score."""
    n = max(len(chat), len(audio), len(clip_heat or []))
    w_chat = cfg.get("detect.chat.weight", 1.0)
    w_audio = cfg.get("detect.audio.weight", 0.7)
    w_clips = cfg.get("detect.viewer_clips.weight", 1.2)

    def at(series, i):
        return max(series[i], 0.0) if series and i < len(series) else 0.0

    return [w_chat * at(chat, i) + w_audio * at(audio, i) + w_clips * at(clip_heat, i) for i in range(n)]


def find_candidates(scores: list[float], chat: list[float], audio: list[float],
                    buckets: list[dict], duration: float, cfg: Config) -> list[Candidate]:
    """Turns score peaks into candidate windows.

    - Strongest buckets are taken first; any bucket within `cooldown` of an
      already-chosen peak is skipped (this also removes overlapping duplicates).
    - Chat reacts a few seconds late, so the window starts well before the
      peak (pre-roll) and ends shortly after it (post-roll).
    """
    bucket = float(cfg.get("detect.bucket_seconds", 5))
    threshold = float(cfg.get("detect.threshold", 3.0))
    pre = float(cfg.get("detect.pre_roll_seconds", 25))
    post = float(cfg.get("detect.post_roll_seconds", 8))
    cooldown = float(cfg.get("detect.cooldown_seconds", 45))

    order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    chosen: list[Candidate] = []
    for i in order:
        if scores[i] < threshold:
            break
        t = i * bucket
        if any(abs(t - c.signals["bucket_t"]) < cooldown for c in chosen):
            continue

        # The audio spike marks the real moment more precisely than chat does:
        # look at this bucket and the two before it for the loudest one.
        peak_i = i
        nearby = [j for j in range(max(0, i - 2), i + 1) if j < len(audio)]
        if nearby:
            loudest = max(nearby, key=lambda j: audio[j])
            if audio[loudest] >= 1.5:
                peak_i = loudest
        peak = peak_i * bucket + bucket / 2

        info = buckets[i] if i < len(buckets) else {}
        chosen.append(Candidate(
            start=max(0.0, peak - pre),
            end=min(duration, peak + post),
            peak=peak,
            score=round(scores[i], 2),
            signals={
                "bucket_t": t,
                "chat_z": round(chat[i], 2) if i < len(chat) else 0.0,
                "audio_z": round(max((audio[j] for j in nearby), default=0.0), 2),
                "unique_chatters": info.get("unique", 0),
                "moods": info.get("moods", {}),
                "clip_calls": info.get("clip_calls", 0),
            },
        ))
    return sorted(chosen, key=lambda c: c.start)
