"""Two-pass AI selection (idea adapted from OpenShorts clip_selection.py, MIT).

Pass 1 (cheap model, text only): score every candidate 0-100.
Pass 2 (strong model, with frames): only the best few get a final verdict -
"is this a self-contained, instantly understandable, rewatchable moment?" -
plus the best start/end times.

Sending frames only for the shortlist is what keeps the AI bill small.
"""
from __future__ import annotations

from ..core import ffmpeg
from ..core.config import Config
from ..core.llm import LLMError
from ..core.models import Candidate, ChatMessage, Word

CHEAP_SYSTEM = """You score moments from a live gaming stream for a short-form clip channel.
You get one candidate window as JSON: detection signals, the streamer's words with times, and a sample of chat.
Score 0-100 how likely this window contains a moment strangers would watch to the end:
something clearly HAPPENS (a fail, a win, a shock, a funny reaction, chaos), it is understandable
without context, and it has a payoff. Ordinary gameplay, menus, waiting and talk about nothing score low.
Use only what is in the data. Reply with JSON only."""

CHEAP_SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
    "additionalProperties": False,
}

STRONG_SYSTEM = """You are a top short-form video editor choosing clips from a live gaming stream.
You get frames from one candidate window (in time order; their times are listed in the JSON) and JSON with
detection signals, the streamer's words with times, and chat.
Decide: is this a self-contained, instantly understandable, rewatchable moment?
- keep: true only if a stranger scrolling with no context would understand it and want to see how it ends.
- virality: 0-100.
- moment_type: one of the listed moment_types.
- best_start / best_end: seconds in the source video. Start where the setup begins (as late as possible while
  still making sense), end right after the reaction - no tail. Stay inside the given window.
- title: a short honest title based only on what the frames and words show.
- why: one sentence.
- facts: 3 to 6 short factual statements of what is visibly happening and what is said (who, what, where,
  numbers such as wanted stars). These are the ONLY facts the hook writer may use, so be concrete and literal.
Never invent events that are not visible in the frames or present in the words. Reply with JSON only."""

STRONG_SCHEMA = {
    "type": "object",
    "properties": {
        "keep": {"type": "boolean"},
        "virality": {"type": "integer"},
        "moment_type": {"type": "string"},
        "why": {"type": "string"},
        "best_start": {"type": "number"},
        "best_end": {"type": "number"},
        "title": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["keep", "virality", "moment_type", "why", "best_start", "best_end", "title", "facts"],
    "additionalProperties": False,
}


def _payload(cand: Candidate, words: list[Word], chat: list[ChatMessage], profile: dict) -> dict:
    """The facts about one candidate, shared by both passes."""
    near_peak = [m for m in chat if cand.peak - 5 <= m.t <= cand.peak + 20][:30]
    return {
        "game": profile.get("name", ""),
        "window": {"start": round(cand.start, 1), "end": round(cand.end, 1), "peak": round(cand.peak, 1)},
        "signals": cand.signals,
        "transcript": [{"t": round(w.start, 1), "w": w.text} for w in words],
        "chat_sample": [{"t": round(m.t, 1), "text": m.text[:120]} for m in near_peak],
    }


def cheap_pass(cands: list[Candidate], words_for: dict[int, list[Word]], chat: list[ChatMessage],
               provider, cfg: Config, profile: dict) -> list[Candidate]:
    """Scores every candidate and returns the shortlist (best first)."""
    for i, cand in enumerate(cands):
        try:
            result = provider.complete_json("score_window", "cheap", CHEAP_SYSTEM,
                                            _payload(cand, words_for.get(i, []), chat, profile), CHEAP_SCHEMA)
            cand.cheap_score = max(0, min(100, float(result["score"])))
            cand.why = result.get("reason", "")
        except LLMError as e:
            # An AI hiccup must not lose the moment: fall back to the raw signal.
            cand.cheap_score = min(100.0, cand.score * 12)
            cand.why = f"cheap pass failed ({e}); used detection score"
    min_score = float(cfg.get("detect.min_cheap_score", 45))
    size = int(cfg.get("detect.shortlist_size", 3))
    ranked = sorted((c for c in cands if c.cheap_score >= min_score), key=lambda c: c.cheap_score, reverse=True)
    return ranked[:size]


def frame_times(cand: Candidate, count: int) -> list[float]:
    """Evenly spaced times across the window, always including the peak."""
    if count <= 1:
        return [cand.peak]
    step = (cand.end - cand.start) / count
    times = [cand.start + step * (k + 0.5) for k in range(count)]
    nearest = min(range(count), key=lambda k: abs(times[k] - cand.peak))
    times[nearest] = cand.peak
    return [round(t, 2) for t in times]


def strong_pass(shortlist: list[Candidate], indexes: dict[int, int], words_for: dict[int, list[Word]],
                chat: list[ChatMessage], video: str, provider, cfg: Config, profile: dict) -> list[Candidate]:
    """Final verdict with frames. Returns only the candidates worth clipping.
    `indexes` maps id(candidate) -> its index in the original list."""
    kept = []
    count = int(cfg.get("detect.frames_per_candidate", 6))
    width = int(cfg.get("detect.frame_width", 512))
    min_virality = float(cfg.get("detect.min_virality", 60))
    for cand in shortlist:
        words = words_for.get(indexes[id(cand)], [])
        times = frame_times(cand, count)
        payload = _payload(cand, words, chat, profile)
        payload["cheap_score"] = cand.cheap_score
        payload["moment_types"] = profile.get("moment_types", [])
        payload["frame_times"] = times
        # The fake provider ignores images, so skip the ffmpeg work for it.
        frames = [] if provider.name == "fake" else ffmpeg.extract_frames(
            cand.video or video, [t - cand.offset for t in times], width)
        try:
            verdict = provider.complete_json("judge_moment", "strong", STRONG_SYSTEM, payload,
                                             STRONG_SCHEMA, images=frames)
        except LLMError as e:
            cand.why = f"strong pass failed: {e}"
            continue
        cand.virality = max(0, min(100, float(verdict["virality"])))
        cand.moment_type = verdict["moment_type"]
        cand.why = verdict["why"]
        cand.signals["title"] = verdict.get("title", "")
        cand.signals["facts"] = verdict.get("facts", [])
        cand.keep = bool(verdict["keep"]) and cand.virality >= min_virality
        # Trust the model's trim only if it is sane: inside the window (with
        # a little slack), in order, and still containing the peak.
        s, e = float(verdict["best_start"]), float(verdict["best_end"])
        if cand.start - 5 <= s < cand.peak < e <= cand.end + 5 and e - s >= 5:
            cand.start, cand.end = max(0.0, s), e
        if cand.keep:
            kept.append(cand)
    return kept
