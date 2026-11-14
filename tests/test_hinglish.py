"""Hindi captions: hallucination clean-up and Devanagari -> Roman Hinglish."""
import json
import sqlite3

import pytest

from clipstudio.core import hinglish
from clipstudio.core.llm import FakeProvider
from clipstudio.core.models import Word
from clipstudio.pipeline import process_video
from tests.sample import make_sample


@pytest.mark.parametrize("devanagari,roman", [
    ("भाई", "bhai"), ("क्या", "kya"), ("गया", "gaya"), ("यार", "yaar"), ("मैं", "main"), ("नहीं", "nahin"),
    ("बच", "bach"), ("देखो", "dekho"), ("ज़िंदा", "zinda"), ("ठीक", "theek"), ("है!", "hai!"), ("भाई,", "bhai,"),
])
def test_rule_based_romanization(devanagari, roman):
    assert hinglish.romanize_rule(devanagari) == roman


def test_hallucinations_are_dropped():
    words = [Word(0, 1, "bhai"), Word(1, 2, "police" + "火" * 300), Word(2, 3, "a" * 40)]
    words += [Word(3 + i, 4 + i, "no") for i in range(6)] + [Word(9, 10, "NOOO!")]
    kept = [w.text for w in hinglish.clean_words(words)]
    assert kept == ["bhai", "no", "no", "no", "NOOO!"]               # max 3 repeats, gaming screams survive


class Romanizer(FakeProvider):
    name = "stub"

    def __init__(self, answer):
        self.answer = answer

    def complete_json(self, task, tier, system, payload, schema, images=None):
        assert task == "romanize"
        return {"words": self.answer(payload["words"])}


def test_ai_romanization_is_used_and_validated():
    words = [Word(0, 1, "भाई"), Word(1, 2, "पुलिस"), Word(2, 3, "peeche"), Word(3, 4, "भाई")]
    good = Romanizer(lambda ws: ["bhai" if w == "भाई" else "police" for w in ws])
    assert [w.text for w in hinglish.romanize_words(words, good)] == ["bhai", "police", "peeche", "bhai"]
    wrong_length = Romanizer(lambda ws: ["x"])                         # unusable answer -> rules
    assert [w.text for w in hinglish.romanize_words(words, wrong_length)] == ["bhai", "pulis", "peeche", "bhai"]
    still_hindi = Romanizer(lambda ws: ["भाई" for _ in ws])
    assert hinglish.romanize_words(words, still_hindi)[0].text == "bhai"


def test_devanagari_setting_without_shaping_falls_back_to_roman(cfg, monkeypatch):
    monkeypatch.setattr(hinglish, "devanagari_supported", lambda: False)
    messages = []
    words = hinglish.prepare_caption_words([Word(0, 1, "क्या")], cfg.with_overrides(
        {"edit.captions.hindi_script": "devanagari"}), None, messages.append)
    assert words[0].text == "kya" and "libraqm" in messages[0]
    monkeypatch.setattr(hinglish, "devanagari_supported", lambda: True)
    kept = hinglish.prepare_caption_words([Word(0, 1, "क्या")], cfg.with_overrides(
        {"edit.captions.hindi_script": "devanagari"}), None, messages.append)
    assert kept[0].text == "क्या"


def test_hindi_clip_gets_roman_captions(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    words = json.loads(sample["words"].read_text())
    hindi = ["भाई", "पुलिस", "पीछे", "है", "क्या", "हो", "गया", "यार"]
    for i, w in enumerate(words):
        w["text"] = hindi[i % len(hindi)]
    sample["words"].write_text(json.dumps(words, ensure_ascii=False))
    clips = process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                          channel="desistreamer", platform="twitch", language="hinglish", log=lambda *_: None)
    assert clips and clips[0]["status"] == "review"
    plan = json.loads(sqlite3.connect(cfg.path("paths.database", "")).execute("SELECT plan FROM clips").fetchone()[0])
    texts = [w["text"] for w in plan["words"]]
    assert texts and not any(hinglish.has_devanagari(t) for t in texts)
    assert {"bhai", "kya", "yaar"} & set(texts)
