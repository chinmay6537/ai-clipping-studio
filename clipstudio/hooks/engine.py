"""Hook engine: picks the 3 best-fitting hook archetypes for a clip and has
the AI fill one template from each, using ONLY facts grounded in the clip.

Why grounded: a hook that promises something the clip does not deliver loses
viewers at 3-8 seconds and can break misleading-metadata rules.

Rotation memory: a template or exact wording used recently on the same
account is skipped, so a channel never looks templated.
"""
from __future__ import annotations

import random
import re
import sqlite3
import time
from dataclasses import asdict, dataclass

import yaml

from ..core import db as dbmod
from ..core.config import Config
from ..core.llm import LLMError


@dataclass
class Hook:
    template_id: str
    archetype: str
    text: str        # on-screen version (short)
    voice: str       # spoken version
    score: float = 0.0


SYSTEM = """You write hooks for short-form gaming clips. A hook is the first line a viewer sees and hears;
it must stop the scroll in the first second.
You get JSON with facts about ONE clip and a few hook templates. For EACH template write:
- voice: the spoken line (max 14 words, natural, said in under 3 seconds)
- text: the on-screen version (max 6 words, readable in under a second, no hashtags, no emoji)
- score: 0-100, how strongly it stops the scroll while staying completely true to the clip
Rules:
- Use ONLY the given facts, transcript and chat. Never promise anything the clip does not show.
- Fill template {slots} with specifics from the facts. If a slot cannot be filled truthfully,
  rephrase the template without it - keep the archetype's idea.
- language "en" = English. language "hinglish" = Hindi written in Roman letters mixed with English,
  the way Indian gamers actually talk.
Reply with JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {"hooks": {"type": "array", "items": {
        "type": "object",
        "properties": {"template_id": {"type": "string"}, "voice": {"type": "string"},
                       "text": {"type": "string"}, "score": {"type": "integer"}},
        "required": ["template_id", "voice", "text", "score"],
        "additionalProperties": False}}},
    "required": ["hooks"],
    "additionalProperties": False,
}

# Used when no AI is available (offline mode) or the AI's hook is unusable.
DEFAULT_SLOTS = {
    "en": {"subject": "he", "action": "tries this", "thing": "this", "number": "3"},
    "hinglish": {"subject": "bhai", "action": "yeh try karta hai", "thing": "yeh", "number": "3"},
}
SHORT_TEXT = {
    "en": {"watch_what": "Watch what happens next", "question": "Would you do this?",
           "challenge": "Guess how this ends", "stakes": "He had ONE job",
           "disbelief": "This shouldn't be possible", "countdown": "Wait for it...",
           "storytime": "It started so normal", "relatable": "We have all done this",
           "reveal": "Nobody noticed this", "contrarian": "This game is broken",
           "reaction": "Wait for his reaction"},
    "hinglish": {"watch_what": "Dekho kya ho gaya", "question": "Tum kya karte?",
                 "challenge": "Batao aage kya hoga", "stakes": "Bas ek kaam tha",
                 "disbelief": "Yeh kaise ho gaya", "countdown": "End tak ruko",
                 "storytime": "Plan simple tha...", "relatable": "Sabne yeh kiya hai",
                 "reveal": "Yeh kisi ne nahi dekha", "contrarian": "Game hi broken hai",
                 "reaction": "Bhai ka reaction dekho"},
}


def load_library(cfg: Config) -> list[dict]:
    path = cfg.root / cfg.get("hooks.library", "hooks/library.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))["templates"]


def recently_used(conn: sqlite3.Connection | None, account_key: str, days: float) -> tuple[set, set]:
    """Template ids and exact wordings used on this account in the last `days` days."""
    if conn is None:
        return set(), set()
    since = time.time() - days * 86400
    rows = conn.execute("SELECT template_id, wording FROM hooks_used WHERE account_key = ? AND created_at >= ?",
                        (account_key, since)).fetchall()
    return {r["template_id"] for r in rows}, {r["wording"].lower() for r in rows}


def _mentions(text: str, words: set[str]) -> bool:
    return bool(words) and any(w in words for w in re.findall(r"[a-z]+", text.lower()))


def pick_templates(library: list[dict], moment_type, lang: str, used_ids: set,
                   weights: dict, rng: random.Random, count: int = 3, avoid: set[str] | None = None) -> list[dict]:
    """Chooses `count` templates, each from a different archetype.

    An archetype scores higher when it has a template written for this exact
    moment type, and by its learned weight (analytics will tune `weights`
    later: archetypes that retain better get picked more)."""
    types = [moment_type] if isinstance(moment_type, str) else list(moment_type)
    avoid = {w.lower() for w in (avoid or set())}
    by_archetype: dict[str, list[dict]] = {}
    for t in library:
        fits = any(m in t["moments"] for m in types) or "any" in t["moments"]
        if t["lang"] == lang and fits and t["id"] not in used_ids and not _mentions(t["text"], avoid):
            by_archetype.setdefault(t["archetype"], []).append(t)

    def is_specific(t: dict) -> bool:
        return any(m in t["moments"] for m in types)

    def archetype_score(name: str) -> float:
        specific = any(is_specific(t) for t in by_archetype[name])
        return float(weights.get(name, 1.0)) * (1.5 if specific else 1.0) + rng.random() * 0.2

    chosen = []
    for name in sorted(by_archetype, key=archetype_score, reverse=True)[:count]:
        options = by_archetype[name]
        specific = [t for t in options if is_specific(t)]
        chosen.append(rng.choice(specific or options))
    return chosen


def fallback_hook(template: dict, game: str) -> Hook:
    """Fills a template with safe generic words (no AI needed)."""
    lang = template["lang"]
    slots = dict(DEFAULT_SLOTS[lang], game=game)
    pattern = template["text"]
    if lang == "en":
        # Generic words must still read correctly: "his face", "wanted to try this".
        pattern = pattern.replace("{subject}'s", "his").replace("to {action}", "to try this")
    else:
        pattern = pattern.replace("{subject}'s", "bhai ka")
    voice = pattern.format(**slots)
    voice = voice[0].upper() + voice[1:]
    # On-screen text must match what is spoken: reuse the line if it is short
    # enough to read at a glance, otherwise say the short version too.
    if len(voice.split()) <= 6:
        text = voice
    else:
        text = voice = SHORT_TEXT[lang][template["archetype"]]
    return Hook(template["id"], template["archetype"], text, voice, 40.0)


def write_hooks(templates: list[dict], clip_facts: dict, provider, cfg: Config,
                used_wordings: set | None = None) -> list[Hook]:
    """Returns the hooks, best first. Always returns at least one usable hook."""
    game = clip_facts.get("game", "the game")
    max_words = int(cfg.get("hooks.max_text_words", 6)) + 1     # "max ~6 words": allow one over
    by_id = {t["id"]: t for t in templates}
    hooks: list[Hook] = []

    if provider.name != "fake" and templates:
        payload = dict(clip_facts, templates=[{"id": t["id"], "archetype": t["archetype"], "text": t["text"]}
                                              for t in templates])
        try:
            result = provider.complete_json("write_hooks", "cheap", SYSTEM, payload, SCHEMA)
            for h in result.get("hooks", []):
                template = by_id.get(h.get("template_id"))
                text, voice = h.get("text", "").strip(), h.get("voice", "").strip()
                if template is None or not text or not voice:
                    continue
                if len(text.split()) > max_words or "{" in text or "{" in voice:
                    continue                                    # too long to read, or an unfilled slot
                if used_wordings and text.lower() in used_wordings:
                    continue                                    # same wording used recently
                hooks.append(Hook(template["id"], template["archetype"], text, voice, float(h.get("score", 50))))
        except LLMError:
            pass                                                # fall through to the generic hooks

    done = {h.template_id for h in hooks}
    hooks += [fallback_hook(t, game) for t in templates if t["id"] not in done]
    return sorted(hooks, key=lambda h: h.score, reverse=True)


def remember(conn: sqlite3.Connection | None, account_key: str, hook: Hook, clip_id: int | None = None) -> None:
    """Records the hook shown on a clip so it is not reused on this account too
    soon. Swapping the hook replaces the record; rejecting the clip frees it."""
    if conn is None:
        return
    if clip_id is not None:
        conn.execute("DELETE FROM hooks_used WHERE clip_id = ?", (clip_id,))
    dbmod.insert(conn, "hooks_used", account_key=account_key, template_id=hook.template_id, wording=hook.text,
                 clip_id=clip_id)


def forget(conn: sqlite3.Connection, clip_id: int) -> None:
    """A rejected clip never reached an audience, so its hook is free again."""
    conn.execute("DELETE FROM hooks_used WHERE clip_id = ?", (clip_id,))
    conn.commit()


def hooks_for_clip(clip_facts: dict, moment_type: str, lang: str, provider, cfg: Config,
                   conn: sqlite3.Connection | None = None, seed: int = 0, profile: dict | None = None) -> list[Hook]:
    """The whole flow for one clip: rotation memory -> pick 3 -> AI fill -> best first."""
    from ..core.config import moment_family

    types = moment_family(profile, moment_type)
    avoid = set((profile or {}).get("avoid_words", []) or [])
    no_game = bool((profile or {}).get("non_game"))      # Just Chatting / IRL: no "every <game> player" hooks
    used_ids, used_wordings = recently_used(conn, lang, float(cfg.get("hooks.rotation_days", 14)))
    rng = random.Random(seed)
    library = load_library(cfg)
    if no_game:
        library = [t for t in library if "{game}" not in t["text"]]
    weights = cfg.get("hooks.archetype_weights", {}) or {}
    if isinstance(weights.get(lang), dict):          # learned weights are kept per language
        weights = weights[lang]
    weights = {k: v for k, v in weights.items() if not isinstance(v, dict)}
    templates = pick_templates(library, types, lang, used_ids, weights, rng,
                               int(cfg.get("hooks.options", 3)), avoid)
    if not templates:                     # everything was used recently: allow repeats rather than no hook
        templates = pick_templates(library, types, lang, set(), {}, rng, int(cfg.get("hooks.options", 3)), avoid)
    return write_hooks(templates, clip_facts, provider, cfg, used_wordings)


def hooks_as_dicts(hooks: list[Hook]) -> list[dict]:
    return [asdict(h) for h in hooks]
