"""Story cut: turns a raw candidate window into a retention-shaped clip.

Rules (from the brief):
  - never cut in the middle of a word
  - jump-cut dead air (silences longer than ~0.6 s) ... except silence close
    to the payoff, which builds tension
  - end right after the reaction: no tail
  - keep the clip between the min and max length
  - the payoff should land before ~70% of the runtime
  - optional cold open: flash the peak for a second, then "rewind" to the setup
"""
from __future__ import annotations

from ..core.config import Config
from ..core.models import Segment, Word


def _snap_forward(t: float, words: list[Word]) -> float:
    """If `t` falls inside a word, move it to the end of that word."""
    for w in words:
        if w.start < t < w.end:
            return w.end
    return t


def _snap_end(t: float, words: list[Word]) -> float:
    """If `t` falls inside a word, extend it to the end of that word."""
    return _snap_forward(t, words)


def _total(segments: list[Segment]) -> float:
    return sum(s.duration for s in segments)


def retime_words(words: list[Word], main_segments: list[Segment], shift: float = 0.0) -> list[Word]:
    """Maps words from stream time to clip time. Words that were cut out are
    dropped. `shift` is the length of a cold-open teaser in front, if any."""
    out = []
    for w in words:
        a, b = source_to_clip_time(w.start, main_segments), source_to_clip_time(w.end, main_segments)
        if a is not None and b is not None and b > a:
            out.append(Word(a + shift, b + shift, w.text))
    return out


def trim_back(segments: list[Segment], seconds: float, words: list[Word]) -> list[Segment]:
    """Removes `seconds` of playtime from the end, never cutting mid-word
    (the new end moves back to the start of a word it would split)."""
    out = [Segment(s.start, s.end) for s in segments]
    left = seconds
    while out and left > 1e-6:
        last = out[-1]
        if last.duration <= left:
            left -= last.duration
            out.pop()
        else:
            new_end = last.end - left
            for w in words:
                if w.start < new_end < w.end:
                    new_end = w.start
            last.end = new_end
            left = 0
            if last.duration <= 0.05:
                out.pop()
    return out


def trim_front(segments: list[Segment], seconds: float, words: list[Word]) -> list[Segment]:
    return _trim_front(segments, seconds, words)


def _trim_front(segments: list[Segment], seconds: float, words: list[Word]) -> list[Segment]:
    """Removes `seconds` of playtime from the start of the cut, then snaps
    the new start forward so it does not land inside a word."""
    out = [Segment(s.start, s.end) for s in segments]
    left = seconds
    while out and left > 1e-6:
        first = out[0]
        if first.duration <= left:
            left -= first.duration
            out.pop(0)
        else:
            first.start = _snap_forward(first.start + left, words)
            left = 0
            if first.duration <= 0.05:
                out.pop(0)
    return out


def source_to_clip_time(t: float, segments: list[Segment]) -> float | None:
    """Maps a time in the source video to a time in the finished clip.
    Returns None if that moment was cut out."""
    offset = 0.0
    for seg in segments:
        if seg.start - 1e-6 <= t <= seg.end + 1e-6:
            return offset + (t - seg.start)
        offset += seg.duration
    return None


def build_cut(start: float, end: float, peak: float, words: list[Word], cfg: Config) -> dict:
    """Builds the cut. Returns a dict with:
      segments        - pieces of the source to keep, in playback order
      words           - caption words re-timed to clip time
      peak_clip_time  - where the payoff lands in the clip
      cold_open       - True if a teaser was added at the front
    """
    min_len = float(cfg.get("story.min_seconds", 15))
    max_len = float(cfg.get("story.max_seconds", 45))
    max_silence = float(cfg.get("story.max_silence_seconds", 0.6))
    keep = float(cfg.get("story.silence_keep_seconds", 0.15))
    guard = float(cfg.get("story.tension_guard_seconds", 3.0))
    tail = float(cfg.get("story.reaction_tail_seconds", 6.0))
    payoff_frac = float(cfg.get("story.payoff_latest_fraction", 0.7))

    words = sorted(words, key=lambda w: w.start)

    # 1. No tail: end shortly after the peak. Never cut mid-word at either end.
    end = _snap_end(min(end, peak + tail), words)
    start = _snap_forward(start, words)
    inside = [w for w in words if w.start >= start - 1e-6 and w.end <= end + 1e-6]

    # 2. Find dead air: the gaps between spoken words (and before the first word).
    #    Only gaps that END before (peak - guard) may be cut - silence right
    #    before the payoff is tension, and a scream is not a "word" at all.
    cuts: list[tuple[float, float]] = []
    edges = [start] + [t for w in inside for t in (w.start, w.end)]
    for k in range(0, len(edges) - 1, 2):
        gap_start, gap_end = edges[k], edges[k + 1]     # previous word end -> next word start
        if gap_end - gap_start > max_silence and gap_end <= peak - guard:
            pad_start = gap_start if k == 0 else gap_start + keep   # nothing to keep before the very start
            cuts.append((pad_start, gap_end - keep))

    def segments_from(cut_list: list[tuple[float, float]]) -> list[Segment]:
        segs, cursor = [], start
        for a, b in sorted(cut_list):
            if a - cursor > 0.05:
                segs.append(Segment(cursor, a))
            cursor = max(cursor, b)
        if end - cursor > 0.05:
            segs.append(Segment(cursor, end))
        return segs

    segments = segments_from(cuts)

    # 3. Too short? Put silences back (shortest first), then reach further back.
    while _total(segments) < min_len and cuts:
        cuts.remove(min(cuts, key=lambda c: c[1] - c[0]))
        segments = segments_from(cuts)
    if _total(segments) < min_len:
        start = max(0.0, start - (min_len - _total(segments)))
        for w in words:                      # do not start inside a word
            if w.start < start < w.end:
                start = w.start
        segments = segments_from(cuts)

    # 4. Too long? Drop time from the front (the setup), never from the payoff.
    if _total(segments) > max_len:
        segments = _trim_front(segments, _total(segments) - max_len, words)

    # 5. Payoff position: if the peak lands too late, shorten the setup.
    total = _total(segments)
    peak_clip = source_to_clip_time(peak, segments)
    if peak_clip is not None and total > 0 and peak_clip / total > payoff_frac:
        needed = (peak_clip - payoff_frac * total) / (1 - payoff_frac)
        allowed = max(0.0, total - (min_len + 0.5))
        if min(needed, allowed) > 0.05:
            segments = _trim_front(segments, min(needed, allowed), words)
        peak_clip = source_to_clip_time(peak, segments)

    # 6. Re-time caption words to clip time (words that were cut out are dropped).
    retimed = retime_words(words, segments)

    # 7. Cold open: show the peak first as a teaser, then play from the setup.
    cold = bool(cfg.get("story.cold_open", True)) and peak_clip is not None and peak_clip > 5.0
    if cold:
        tease = float(cfg.get("story.cold_open_seconds", 1.0))
        teaser = Segment(max(0.0, peak - 0.3), max(0.0, peak - 0.3) + tease)
        segments = [teaser] + segments
        retimed = [Word(w.start + tease, w.end + tease, w.text) for w in retimed]
        peak_clip += tease

    return {
        "segments": segments,
        "words": retimed,
        "peak_clip_time": peak_clip if peak_clip is not None else 0.0,
        "cold_open": cold,
    }
