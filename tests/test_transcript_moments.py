"""Moments from the transcript (podcasts, talks, YouTube videos)."""
import json

from clipstudio.core.llm import FakeProvider
from clipstudio.core.models import Candidate, Word
from clipstudio.detect import transcript_moments as tm
from clipstudio.pipeline import process_video
from tests.sample import make_sample


def talk(seconds=180, every=0.4):
    """A steady stream of words with a sentence end every 12 words."""
    words, t, n = [], 0.0, 0
    while t < seconds:
        n += 1
        words.append(Word(round(t, 2), round(t + 0.3, 2), f"word{n}" + ("." if n % 12 == 0 else "")))
        t += every
    return words


def test_sentences_split_on_punctuation_and_pauses():
    words = [Word(0, .3, "This"), Word(.4, .7, "works."), Word(2.0, 2.3, "New"), Word(2.4, 2.7, "thought"),
             Word(4.0, 4.3, "after"), Word(4.4, 4.7, "pause")]
    sentences = tm.sentences_from_words(words)
    assert [s.text for s in sentences] == ["This works.", "New thought", "after pause"]


def test_offline_picks_fit_the_length_and_never_overlap(cfg):
    sentences = tm.sentences_from_words(talk())
    picked = tm.heuristic_moments(sentences, cfg, 4, {})
    assert 1 <= len(picked) <= 4
    for c in picked:
        assert cfg.get("story.min_seconds") <= c.end - c.start <= cfg.get("story.max_seconds")
        assert c.start < c.peak < c.end and c.signals["source"] == "transcript"
    for a, b in zip(picked, picked[1:]):
        assert a.end <= b.start or b.end <= a.start


class Finder(FakeProvider):
    name = "stub"

    def __init__(self, clips):
        self.clips, self.payloads = clips, []

    def complete_json(self, task, tier, system, payload, schema, images=None):
        assert task == "find_moments" and "hook" in system
        self.payloads.append(payload)
        return {"clips": self.clips}


def test_ai_picks_are_validated(cfg):
    words = talk()
    good = {"start_sentence": 2, "end_sentence": 7, "payoff_sentence": 6, "title": "The big reveal", "score": 88,
            "reason": "clear payoff"}
    too_short = {"start_sentence": 3, "end_sentence": 3, "payoff_sentence": 3, "title": "x", "score": 99, "reason": ""}
    unknown = {"start_sentence": 900, "end_sentence": 905, "payoff_sentence": 901, "title": "x", "score": 99, "reason": ""}
    provider = Finder([good, too_short, unknown])
    found = tm.find_moments(words, [], provider, cfg, k=3, game="Podcast")
    assert len(found) >= 1 and found[0].signals["title"] == "The big reveal" and found[0].cheap_score == 88
    assert provider.payloads[0]["video_topic"] == "Podcast"
    sentences = tm.sentences_from_words(words)
    assert found[0].start == sentences[2].start and found[0].end == sentences[7].end


def test_merge_keeps_spike_signals_with_sentence_bounds():
    spike = Candidate(start=40, end=73, peak=65, score=6, signals={"bucket_t": 60, "chat_z": 9})
    covering = Candidate(start=50, end=80, peak=70, score=5, signals={"source": "transcript", "title": "Clutch"})
    separate = Candidate(start=100, end=130, peak=120, score=5, signals={"source": "transcript"})
    merged = tm.merge([spike], [covering, separate])
    assert len(merged) == 2
    assert (merged[0].start, merged[0].end, merged[0].peak) == (50, 80, 65)
    assert merged[0].signals["chat_z"] == 9 and merged[0].signals["title"] == "Clutch"


def test_talking_video_without_chat_gets_clips(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    sample["words"].write_text(json.dumps([{"start": w.start, "end": w.end, "text": w.text} for w in talk(98)]))
    clips = process_video(sample["video"], cfg, words_file=sample["words"], channel="podcaster", platform="file",
                          finder="transcript", max_clips=2, log=lambda *_: None)
    assert 1 <= len(clips) <= 2
    assert all(c["status"] in ("review", "failed_qa") for c in clips)
