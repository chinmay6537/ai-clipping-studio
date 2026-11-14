"""Unit tests for the story cut (retention structure)."""
from clipstudio.core.models import Word
from clipstudio.story.cut import build_cut


def speech(start, end, step=0.35, length=0.3):
    words, t = [], start
    while t + length <= end:
        words.append(Word(round(t, 3), round(t + length, 3), "word"))
        t += step
    return words


def boundaries_inside_words(segments, words):
    """Every cut point that lands strictly inside a spoken word."""
    bad = []
    for seg in segments:
        for edge in (seg.start, seg.end):
            bad += [(edge, w) for w in words if w.start + 1e-6 < edge < w.end - 1e-6]
    return bad


def test_cuts_dead_air_but_keeps_tension_silence(cfg):
    # speech 0-10, pause 10-13 (dead air), speech 13-20, pause, one word at 22.6, peak at 23
    words = speech(0, 10) + speech(13, 20) + [Word(22.6, 22.9, "what")]
    cut = build_cut(0, 31, 23, words, cfg)
    main = cut["segments"][1:] if cut["cold_open"] else cut["segments"]

    kept = lambda t: any(s.start <= t <= s.end for s in main)   # noqa: E731
    assert not kept(11.5)            # middle of the dead air is gone
    assert kept(21.5)                # silence right before the payoff is kept
    assert main[-1].end <= 23 + cfg.get("story.reaction_tail_seconds") + 0.01   # no tail
    assert not boundaries_inside_words(main, words)


def test_length_and_payoff_position(cfg):
    words = speech(0, 76)
    cut = build_cut(0, 80, 70, words, cfg)
    main = cut["segments"][1:] if cut["cold_open"] else cut["segments"]
    total = sum(s.duration for s in main)
    assert cfg.get("story.min_seconds") - 1 <= total <= cfg.get("story.max_seconds") + 0.01
    tease = cfg.get("story.cold_open_seconds") if cut["cold_open"] else 0
    assert (cut["peak_clip_time"] - tease) / total <= cfg.get("story.payoff_latest_fraction") + 0.02
    assert not boundaries_inside_words(main, words)


def test_short_window_is_extended_to_minimum(cfg):
    cut = build_cut(20, 25, 22, speech(0, 30), cfg)
    total = sum(s.duration for s in cut["segments"][1:] if cut["cold_open"]) or \
        sum(s.duration for s in cut["segments"])
    assert total >= cfg.get("story.min_seconds") - 0.01


def test_cold_open_teaser_and_word_retiming(cfg):
    words = speech(0, 20)
    cut = build_cut(0, 31, 23, words, cfg)
    assert cut["cold_open"]
    teaser = cut["segments"][0]
    assert abs(teaser.duration - cfg.get("story.cold_open_seconds")) < 1e-6
    assert teaser.start <= 23 <= teaser.end                     # the teaser shows the peak
    total = sum(s.duration for s in cut["segments"])
    starts = [w.start for w in cut["words"]]
    assert starts == sorted(starts)                             # captions stay in order
    assert all(teaser.duration <= w.start and w.end <= total + 1e-6 for w in cut["words"])


def test_works_with_no_words_at_all(cfg):
    cut = build_cut(40, 73, 65, [], cfg)                        # a scream-only moment
    assert cut["segments"] and cut["words"] == []
