"""Caption text clean-up for Indian streams.

1. clean_words(): Whisper sometimes hallucinates on noisy game audio - text
   in the wrong script, one token repeated hundreds of times. Those words
   are dropped before they can become captions or reach the AI.

2. romanize_words(): Whisper writes Hindi speech in Devanagari (भाई क्या हो
   गया). The Hinglish channels caption in Roman letters, the way Indian
   gamers type ("bhai kya ho gaya"). The cheap AI model does the
   conversion (it knows "पुलिस" is "police"); without AI, a rule-based
   transliteration is used.
"""
from __future__ import annotations

import re

from ..core.models import Word
from .llm import LLMError

DEVANAGARI = re.compile(r"[ऀ-ॿ]")
# Letters we expect in English / Hinglish / Hindi speech, plus digits and light punctuation.
ALLOWED = re.compile(r"[A-Za-zÀ-ɏऀ-ॿ0-9'’\-.,!?%&]+")
MAX_WORD_CHARS = 24
MAX_REPEATS = 3

SYSTEM = """Convert Hindi words written in Devanagari into the way Indian gamers write them in English letters
(Hinglish, as typed in chat), e.g. भाई -> bhai, क्या -> kya, नहीं -> nahi, यार -> yaar, देखो -> dekho.
English loanwords go back to their English spelling: पुलिस -> police, गेम -> game, कार -> car.
Keep punctuation attached to a word. Return JSON {"words": [...]} with exactly one entry per input word,
in the same order. Reply with JSON only."""

SCHEMA = {"type": "object", "properties": {"words": {"type": "array", "items": {"type": "string"}}},
          "required": ["words"], "additionalProperties": False}


def has_devanagari(text: str) -> bool:
    return bool(DEVANAGARI.search(text))


def clean_words(words: list[Word]) -> list[Word]:
    """Drops hallucinated words: anything in an unexpected script, absurdly
    long tokens, and the same word repeated more than a few times in a row."""
    out: list[Word] = []
    repeats = 0
    for w in words:
        text = "".join(ALLOWED.findall(w.text)).strip()
        if not text or len(text) > MAX_WORD_CHARS or len(text) < len(w.text.strip()) * 0.6:
            continue
        if out and text.lower() == out[-1].text.lower():
            repeats += 1
            if repeats >= MAX_REPEATS:
                continue
        else:
            repeats = 0
        out.append(Word(w.start, w.end, text))
    return out


# ---- rule-based fallback ------------------------------------------------------------
_CONSONANT_END = re.compile(r"[क-हक़-य़]़?$")
_ITRANS_RULES = [(".N", "n"), ("M", "n"), ("~N", "n"), ("R^i", "ri"), ("RRi", "ri"), ("Ch", "chh"),
                 ("j~n", "gy"), ("GY", "gy"), ("x", "ksh"), ("Sh", "sh"), (".h", ""), (".", ""),
                 ("AI", "ai"), ("AU", "au")]


def romanize_rule(word: str) -> str:
    """Devanagari -> Roman by rules (good enough when there is no AI):
    भाई->bhai, क्या->kya, यार->yaar, नहीं->nahin, ज़िंदा->zinda."""
    from indic_transliteration import sanscript
    from indic_transliteration.sanscript import transliterate

    core = "".join(ch for ch in word if DEVANAGARI.match(ch))
    tail = word[len(word.rstrip("!?.,")):]          # keep trailing punctuation
    if not core:
        return word
    it = transliterate(core, sanscript.DEVANAGARI, sanscript.ITRANS)
    if _CONSONANT_END.search(core) and it.endswith("a") and len(it) > 2:
        it = it[:-1]                                 # Hindi drops the final inherent vowel: पुलिस = pulis
    for a, b in _ITRANS_RULES:
        it = it.replace(a, b)
    it = re.sub(r"([AIU])n$", lambda m: m.group(1).lower() + "n", it)   # नहीं = nahin, हाँ = han
    it = re.sub(r"A$", "a", it)
    it = re.sub(r"I$", "i", it)
    it = re.sub(r"U$", "u", it)
    it = it.replace("A", "aa").replace("I", "ee").replace("U", "oo")
    return it.lower() + tail


def romanize_words(words: list[Word], provider=None) -> list[Word]:
    """Words with Devanagari become Roman Hinglish; others are untouched."""
    hindi = sorted({w.text for w in words if has_devanagari(w.text)})
    if not hindi:
        return words
    mapping: dict[str, str] = {}
    if provider is not None and provider.name != "fake":
        try:
            result = provider.complete_json("romanize", "cheap", SYSTEM, {"words": hindi}, SCHEMA)
            converted = result.get("words", [])
            if len(converted) == len(hindi):
                for src, dst in zip(hindi, converted):
                    dst = str(dst).strip()
                    if dst and not has_devanagari(dst) and len(dst) <= MAX_WORD_CHARS:
                        mapping[src] = dst
        except LLMError:
            pass
    return [Word(w.start, w.end, mapping.get(w.text) or romanize_rule(w.text)) if has_devanagari(w.text) else w
            for w in words]


def devanagari_supported() -> bool:
    """Devanagari captions need text shaping (libraqm) for joined letters."""
    from PIL import features

    return bool(features.check("raqm"))


def prepare_caption_words(words: list[Word], cfg, provider=None, log=print) -> list[Word]:
    """Cleans hallucinations, then decides the script for Hindi words."""
    words = clean_words(words)
    if not any(has_devanagari(w.text) for w in words):
        return words
    wanted = cfg.get("edit.captions.hindi_script", "roman")
    if wanted == "devanagari":
        if devanagari_supported():
            return words
        log("captions: Devanagari needs libraqm for text shaping (brew install libraqm) - using Roman Hinglish")
    return romanize_words(words, provider)
