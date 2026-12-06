"""Moments from what is SAID - for podcasts, talks, interviews, vlogs and any
YouTube video without live chat (gameplay spikes come from detect/scorer.py).

  1. the whole video is transcribed (local Whisper on a Mac: free)
  2. the transcript is cut into sentences, then into ~10-minute chunks
  3. the cheap AI model picks the best standalone clips in each chunk:
     starts on a hook, makes sense alone, has a payoff, fits the length
  4. without an AI key, a simple scorer picks lively, talk-dense stretches

The result is ordinary Candidates, so selection, editing, captions and QA
are exactly the same as for live streams.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.config import Config
from ..core.llm import LLMError
from ..core.models import Candidate, Word

CHUNK_SECONDS = 600


@dataclass
class Sentence:
    index: int
    start: float
    end: float
    text: str


def sentences_from_words(words: list[Word], max_words: int = 30, gap: float = 0.8) -> list[Sentence]:
    """Splits words at sentence punctuation, long pauses, or after `max_words`."""
    out, current = [], []
    for i, w in enumerate(words):
        current.append(w)
        next_gap = words[i + 1].start - w.end if i + 1 < len(words) else 99
        if re.search(r"[.!?…]$", w.text) or next_gap > gap or len(current) >= max_words:
            out.append(Sentence(len(out), current[0].start, current[-1].end, " ".join(x.text for x in current)))
            current = []
    return out


SYSTEM = """You are a top short-form video editor. You get part of a video's transcript as numbered sentences
with their start times in seconds. Pick the best moments to post as vertical short clips.
Every clip must:
- start on a hook: its first sentence makes a stranger want to keep watching (no "so", "and", "um" openers)
- make sense on its own, without the rest of the video
- have a payoff: a punchline, surprising fact, strong opinion, story ending, or big reaction
- last between {min_s} and {max_s} seconds
Return up to {k} clips, best first, that do not overlap: start_sentence, end_sentence, payoff_sentence
(the sentence where the payoff lands), a short honest title, score 0-100 (how likely strangers watch to
the end), and a one-line reason. Use only what is in the transcript. Reply with JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {"start_sentence": {"type": "integer"}, "end_sentence": {"type": "integer"},
                       "payoff_sentence": {"type": "integer"}, "title": {"type": "string"},
                       "score": {"type": "integer"}, "reason": {"type": "string"}},
        "required": ["start_sentence", "end_sentence", "payoff_sentence", "title", "score", "reason"],
        "additionalProperties": False}}},
    "required": ["clips"],
    "additionalProperties": False,
}


def _chunks(sentences: list[Sentence]) -> list[list[Sentence]]:
    out, current = [], []
    for s in sentences:
        if current and s.end - current[0].start > CHUNK_SECONDS:
            out.append(current)
            current = []
        current.append(s)
    if current:
        out.append(current)
    return out


def _candidate(sentences: list[Sentence], a: int, b: int, payoff: int, score: float, title: str, why: str,
               loudness: dict[int, float]) -> Candidate:
    start, end = sentences[a].start, sentences[b].end
    p = sentences[min(max(payoff, a), b)]
    # The payoff's loudest second marks the peak (cold open, punch-in, freeze all key off it).
    seconds = [s for s in range(int(p.start), int(p.end) + 1) if s in loudness]
    peak = max(seconds, key=lambda s: loudness[s]) + 0.5 if seconds else p.start + 0.6 * (p.end - p.start)
    peak = min(max(peak, start + 1.0), end - 0.3)
    cand = Candidate(start=round(start, 2), end=round(end, 2), peak=round(peak, 2), score=round(score / 12, 2),
                     signals={"source": "transcript", "title": title, "bucket_t": round(peak, 1)})
    cand.cheap_score = float(max(0, min(100, score)))
    cand.why = why
    return cand


def ai_moments(sentences: list[Sentence], provider, cfg: Config, k: int, loudness: dict[int, float],
               game: str = "") -> list[Candidate]:
    min_s, max_s = float(cfg.get("story.min_seconds", 15)), float(cfg.get("story.max_seconds", 45))
    system = SYSTEM.format(min_s=int(min_s), max_s=int(max_s), k=k)
    out: list[Candidate] = []
    for chunk in _chunks(sentences):
        payload = {"video_topic": game, "sentences": [{"i": s.index, "t": round(s.start, 1), "text": s.text}
                                                      for s in chunk]}
        try:
            result = provider.complete_json("find_moments", "cheap", system, payload, SCHEMA)
        except LLMError:
            continue
        valid = {s.index for s in chunk}
        for c in result.get("clips", []):
            a, b, pay = int(c["start_sentence"]), int(c["end_sentence"]), int(c["payoff_sentence"])
            if a not in valid or b not in valid or b < a:
                continue
            length = sentences[b].end - sentences[a].start
            if not min_s * 0.7 <= length <= max_s * 1.4:
                continue
            out.append(_candidate(sentences, a, b, pay, float(c["score"]), c.get("title", ""), c.get("reason", ""),
                                  loudness))
    return out


def heuristic_moments(sentences: list[Sentence], cfg: Config, k: int, loudness: dict[int, float]) -> list[Candidate]:
    """No AI: windows of whole sentences around the target length, scored by how
    lively they are (loudness swings, talk speed, ! and ?)."""
    min_s, max_s = float(cfg.get("story.min_seconds", 15)), float(cfg.get("story.max_seconds", 45))
    target = (min_s + max_s) / 2
    scored = []
    for a in range(len(sentences)):
        b = a
        while b + 1 < len(sentences) and sentences[b].end - sentences[a].start < target:
            b += 1
        length = sentences[b].end - sentences[a].start
        if length < min_s or length > max_s:
            continue
        secs = [loudness[s] for s in range(int(sentences[a].start), int(sentences[b].end)) if s in loudness]
        swing = (max(secs) - sorted(secs)[len(secs) // 2]) if secs else 0.0
        words = sum(len(s.text.split()) for s in sentences[a:b + 1])
        punch = sum(s.text.count("!") + s.text.count("?") for s in sentences[a:b + 1])
        score = min(100.0, 30 + 2.0 * swing + 6 * words / length + 4 * punch)
        loudest = max(range(a, b + 1), key=lambda i: max((loudness.get(s, -99) for s in
                                                          range(int(sentences[i].start), int(sentences[i].end) + 1)),
                                                         default=-99))
        scored.append(_candidate(sentences, a, b, loudest, score, "", "offline pick: lively stretch", loudness))
    scored.sort(key=lambda c: c.cheap_score, reverse=True)
    picked: list[Candidate] = []
    for c in scored:
        if all(c.end <= p.start or c.start >= p.end for p in picked):
            picked.append(c)
        if len(picked) >= k:
            break
    return picked


def find_moments(words: list[Word], loudness_per_second: list[float], provider, cfg: Config, k: int,
                 game: str = "") -> list[Candidate]:
    """Best `k`-ish clip candidates from a full transcript (times in video time)."""
    sentences = sentences_from_words(words)
    if not sentences:
        return []
    loudness = {i: v for i, v in enumerate(loudness_per_second)}
    found = ai_moments(sentences, provider, cfg, k, loudness, game) if provider.name != "fake" else []
    if not found:
        found = heuristic_moments(sentences, cfg, k, loudness)
    found.sort(key=lambda c: c.cheap_score or 0, reverse=True)
    return found[: max(k * 2, k)]


def merge(spikes: list[Candidate], transcript: list[Candidate]) -> list[Candidate]:
    """Combines both finders. A spike moment keeps its measured signals and peak; when a
    transcript moment covers the same spot, the spike borrows its sentence-aligned start
    and end (so the clip starts on a full thought). Other transcript moments are added."""
    out = list(spikes)
    for t in transcript:
        hit = next((s for s in out if min(s.end, t.end) - max(s.start, t.start)
                    >= 0.5 * min(s.end - s.start, t.end - t.start)), None)
        if hit is None:
            out.append(t)
            continue
        if t.start <= hit.peak <= t.end and hit.signals.get("source") != "transcript":
            hit.start, hit.end = t.start, max(t.end, hit.peak + 2.0)
            hit.signals.update(source="spikes+transcript", title=t.signals.get("title", ""))
    return sorted(out, key=lambda c: c.start)
