"""Unit tests for caption grouping, timing and safe zones."""
from clipstudio.core.models import Word
from clipstudio.edit import captions


def words_at(*specs):
    return [Word(s, e, t) for s, e, t in specs]


def test_grouping_respects_word_limit_and_pauses():
    words = words_at((0, .3, "he"), (.35, .6, "had"), (.65, .9, "one"), (.95, 1.2, "job"),
                     (3.0, 3.3, "and"), (3.35, 3.6, "then"))
    groups = captions.group_words(words, max_words=3, max_chars=18, max_gap=0.5)
    assert [[w.text for w in g] for g in groups] == [["he", "had", "one"], ["job"], ["and", "then"]]


def test_events_never_overlap_and_follow_the_words():
    words = words_at((0, .3, "watch"), (.35, .6, "what"), (.65, .9, "happens"), (.95, 1.2, "next"))
    events = captions.caption_events(captions.group_words(words, 3, 18, 0.5))
    assert len(events) == len(words)
    for a, b in zip(events, events[1:]):
        assert a.end <= b.start + 1e-9
    for ev, w in zip(events, words):
        assert abs(ev.start - w.start) < 1e-9          # highlight starts when the word is spoken
        assert ev.texts[ev.active] == w.text


def test_whisper_punctuation_is_cleaned():
    words = words_at((0, .3, "Okay,"), (.35, .6, "jump."), (.65, .9, "what?!"))
    events = captions.caption_events(captions.group_words(words, 3, 18, 0.5))
    assert events[0].texts == ["Okay", "jump", "what?!"]


def test_long_lines_shrink_to_stay_inside_safe_zone(cfg):
    safe = cfg.get("edit.safe_zone")
    width = cfg.get("edit.width")
    for texts in (["ok"], ["he", "had", "one"], ["congratulations", "extraordinarily", "unbelievable"]):
        left, top, right, bottom = captions.layout_line(texts, cfg)["bbox"]
        assert left >= safe["left"]
        assert right <= width - safe["right"]          # clear of the TikTok / Reels buttons


def test_caption_strip_is_inside_vertical_safe_zone(cfg):
    safe = cfg.get("edit.safe_zone")
    y, h = captions.strip_geometry(cfg)
    assert y >= safe["top"]
    assert y + h <= cfg.get("edit.height") - safe["bottom"]


def test_caption_track_covers_the_whole_clip(cfg, tmp_path):
    words = words_at((1.0, 1.3, "no"), (1.35, 1.7, "way"))
    track = captions.build_caption_track(words, 5.0, cfg, tmp_path)
    durations = [float(line.split()[1]) for line in track.read_text().splitlines() if line.startswith("duration")]
    assert abs(sum(durations) - 5.0) < 0.01
    assert (tmp_path / "cap_0000.png").exists()
