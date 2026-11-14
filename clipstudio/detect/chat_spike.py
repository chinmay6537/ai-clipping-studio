"""Chat-spike detection.

The idea: count how many DIFFERENT people chat in each short bucket of time
and compare that with the channel's own recent normal level (a z-score).
Counting unique chatters, not messages, means one spammer cannot fake a spike,
and comparing with the channel's own baseline means a 200-viewer stream and a
50,000-viewer stream are judged fairly.
"""
from __future__ import annotations

import re
import statistics

from ..core.models import ChatMessage


def _phrase_pattern(phrases: list[str]) -> re.Pattern:
    """Builds a regex that matches any of the phrases as WHOLE words,
    ignoring case. 'lol' matches 'LOL!!' but not 'lollipop'."""
    parts = sorted((re.escape(p.strip()) for p in phrases if p.strip()), key=len, reverse=True)
    if not parts:
        return re.compile(r"(?!x)x")   # matches nothing
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


def build_matchers(profile: dict) -> tuple[dict[str, re.Pattern], re.Pattern]:
    """Turns the profile's hype words and clip calls into regex matchers."""
    moods = {mood: _phrase_pattern(words) for mood, words in profile.get("hype_words", {}).items()}
    clip_calls = _phrase_pattern(profile.get("clip_calls", []))
    return moods, clip_calls


def bucket_chat(messages: list[ChatMessage], bucket: float, duration: float,
                moods: dict[str, re.Pattern], clip_calls: re.Pattern) -> list[dict]:
    """Groups chat into buckets of `bucket` seconds. For each bucket returns:
    unique chatters, message count, how many chatters used each mood's hype
    words, and how many different people asked for a clip."""
    n = max(1, int(duration // bucket) + (1 if duration % bucket else 0))
    users: list[set] = [set() for _ in range(n)]
    counts = [0] * n
    mood_users: list[dict[str, set]] = [{m: set() for m in moods} for _ in range(n)]
    clip_users: list[set] = [set() for _ in range(n)]

    for msg in messages:
        i = int(msg.t // bucket)
        if not 0 <= i < n:
            continue
        users[i].add(msg.user)
        counts[i] += 1
        for mood, pattern in moods.items():
            if pattern.search(msg.text):
                mood_users[i][mood].add(msg.user)
        if clip_calls.search(msg.text):
            clip_users[i].add(msg.user)

    return [{
        "t": i * bucket,
        "unique": len(users[i]),
        "messages": counts[i],
        "moods": {m: len(u) for m, u in mood_users[i].items()},
        "clip_calls": len(clip_users[i]),
    } for i in range(n)]


def rolling_z(values: list[float], baseline_buckets: int, min_buckets: int, min_std: float) -> list[float]:
    """z-score of each value against the buckets BEFORE it.

    z = (value - recent average) / recent spread.
    `min_std` is a floor on the spread so a dead-quiet chat does not turn
    two messages into a huge spike. Buckets without enough history score 0.
    """
    out = []
    for i, value in enumerate(values):
        history = values[max(0, i - baseline_buckets):i]
        if len(history) < min_buckets:
            out.append(0.0)
            continue
        mean = statistics.fmean(history)
        std = max(statistics.pstdev(history), min_std)
        out.append((value - mean) / std)
    return out


def chat_scores(buckets: list[dict], baseline_buckets: int, min_buckets: int,
                min_std: float, hype_bonus: float, clip_call_bonus: float) -> list[float]:
    """Final chat score per bucket: the unique-chatter z-score, plus a bonus
    when chatters use hype words and when at least two people call for a clip."""
    z = rolling_z([float(b["unique"]) for b in buckets], baseline_buckets, min_buckets, min_std)
    scores = []
    for b, zi in zip(buckets, z):
        score = zi
        if zi > 0 and b["unique"]:
            hype_users = max(b["moods"].values(), default=0)
            score += hype_bonus * 2 * min(1.0, hype_users / b["unique"])
            if b["clip_calls"] >= 2:
                score += clip_call_bonus
        scores.append(score)
    return scores
