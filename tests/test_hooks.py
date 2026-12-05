"""Unit tests for the hook engine and hook placement."""
import random

from clipstudio.core import db as dbmod
from clipstudio.edit import hook_overlay
from clipstudio.edit.captions import strip_geometry
from clipstudio.edit.layout import FACECAM_PANEL_HEIGHT
from clipstudio.hooks import engine


class StubProvider:
    """Pretends to be the AI and returns whatever hooks the test gives it."""
    name = "stub"

    def __init__(self, hooks):
        self.hooks = hooks

    def complete_json(self, task, tier, system, payload, schema, images=None):
        self.payload = payload
        return {"hooks": self.hooks}


def test_library_has_100_valid_templates(cfg):
    library = engine.load_library(cfg)
    assert len(library) >= 100
    assert len({t["id"] for t in library}) == len(library)
    assert {t["lang"] for t in library} == {"en", "hinglish"}
    for t in library:
        t["text"].format(subject="s", action="a", thing="t", game="g", number="3")   # only known slots


def test_picks_three_different_archetypes_in_the_right_language(cfg):
    library = engine.load_library(cfg)
    for lang in ("en", "hinglish"):
        picked = engine.pick_templates(library, "police_chase", lang, set(), {}, random.Random(1))
        assert len(picked) == 3
        assert len({t["archetype"] for t in picked}) == 3
        assert all(t["lang"] == lang for t in picked)
        assert all("police_chase" in t["moments"] or "any" in t["moments"] for t in picked)


def test_rotation_memory_skips_recently_used_templates(cfg, tmp_path):
    conn = dbmod.connect(tmp_path / "hooks.db")
    library = engine.load_library(cfg)
    first = engine.pick_templates(library, "police_chase", "en", set(), {}, random.Random(1))
    for t in first:
        engine.remember(conn, "en", engine.fallback_hook(t, "GTA 6"))
    used_ids, used_wordings = engine.recently_used(conn, "en", days=14)
    assert used_ids == {t["id"] for t in first}
    second = engine.pick_templates(library, "police_chase", "en", used_ids, {}, random.Random(1))
    assert not {t["id"] for t in second} & used_ids
    assert engine.recently_used(conn, "hinglish", days=14)[0] == set()     # other accounts unaffected


def test_learned_weights_bias_the_archetype_choice(cfg):
    library = engine.load_library(cfg)
    picked = engine.pick_templates(library, "funny_reaction", "en", set(), {"relatable": 10.0}, random.Random(3))
    assert picked[0]["archetype"] == "relatable"


def test_ai_hooks_are_validated_and_sorted(cfg):
    library = engine.load_library(cfg)
    templates = engine.pick_templates(library, "police_chase", "en", set(), {}, random.Random(1))
    ids = [t["id"] for t in templates]
    provider = StubProvider([
        {"template_id": ids[0], "voice": "Watch him outrun five stars on a scooter", "text": "5 stars. One scooter.", "score": 70},
        {"template_id": ids[1], "voice": "ok", "text": "this on-screen hook is far too long to read in one second", "score": 99},
        {"template_id": "made_up_id", "voice": "x", "text": "y", "score": 99},
        {"template_id": ids[2], "voice": "He had {number} stars", "text": "Unfilled {slot}", "score": 95},
    ])
    hooks = engine.write_hooks(templates, {"game": "GTA 6", "facts": ["five wanted stars", "scooter"]}, provider, cfg)
    assert len(hooks) == 3                                   # always three options
    assert hooks[0].text == "5 stars. One scooter."          # the only valid AI hook wins
    assert all(len(h.text.split()) <= 7 and "{" not in h.text + h.voice for h in hooks)
    assert provider.payload["facts"] == ["five wanted stars", "scooter"]   # the AI saw the grounding facts


def test_offline_fallback_hooks_are_short_and_filled(cfg):
    for lang in ("en", "hinglish"):
        hooks = engine.hooks_for_clip({"game": "GTA 6"}, "heist_fail", lang,
                                      type("Fake", (), {"name": "fake"})(), cfg, None, seed=5)
        assert len(hooks) == 3
        assert all(h.text and h.voice and "{" not in h.voice and len(h.text.split()) <= 6 for h in hooks)


def test_hook_box_stays_in_safe_zone_and_clear_of_captions_and_face(cfg, tmp_path):
    safe, width = cfg.get("edit.safe_zone"), cfg.get("edit.width")
    caption_top, _ = strip_geometry(cfg)
    long_text = "This shouldn't be possible in Grand Theft Auto six at all honestly"
    for text in ("He had ONE job", long_text):
        _, w, h = hook_overlay.render_hook(text, cfg, tmp_path / "hook.png")
        for layout in ("blur_fill", "center_crop", "facecam_split"):
            x, y = hook_overlay.hook_position(layout, w, h, cfg)
            assert x >= safe["left"] and x + w <= width - safe["right"]
            assert y >= safe["top"] and y + h <= caption_top
            if layout == "facecam_split":
                assert y >= FACECAM_PANEL_HEIGHT             # never on the streamer's face


def test_offline_hooks_read_grammatically(cfg):
    possessive = {"id": "x1", "archetype": "watch_what", "lang": "en", "text": "Watch {subject}'s face when it happens",
                  "moments": ["any"], "intensity": 1}
    infinitive = {"id": "x2", "archetype": "storytime", "lang": "en", "text": "{subject} just wanted to {action}",
                  "moments": ["any"], "intensity": 1}
    assert engine.fallback_hook(possessive, "GTA 6").voice == "Watch his face when it happens"
    assert engine.fallback_hook(infinitive, "GTA 6").voice == "He just wanted to try this"
