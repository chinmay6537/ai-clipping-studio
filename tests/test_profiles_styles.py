"""Game profiles (GTA 6, GTA V, VALORANT) and the variety engine."""
import json
import random
import re
import sqlite3
from pathlib import Path

import pytest

from clipstudio.core.config import ROOT, load_profile, moment_family
from clipstudio.edit import captions
from clipstudio.edit.style import style_overrides
from clipstudio.hooks import engine
from clipstudio.pipeline import process_video
from tests.sample import make_sample

PROFILES = sorted(p.stem for p in (ROOT / "profiles").glob("*.yaml"))
LIBRARY_TYPES = {"police_chase", "heist_fail", "heist_win", "glitch_or_bug", "npc_chaos", "stunt",
                 "crash_or_explosion", "funny_reaction", "rage", "discovery_or_easter_egg"}


def test_there_are_at_least_two_games():
    assert {"general", "gta6", "gta5", "valorant"} <= set(PROFILES)


@pytest.mark.parametrize("name", PROFILES)
def test_profile_is_complete(cfg, name):
    p = load_profile(cfg, name)
    required = ("name", "hype_words", "clip_calls", "moment_types", "hashtags")
    if name != "general":                                   # the general profile fits every category
        required += ("twitch_category",)
    for key in required:
        assert p.get(key), f"{name}: missing {key}"
    for moment, mapped in (p.get("hook_moment_map") or {}).items():
        assert moment in p["moment_types"] and set(mapped) <= LIBRARY_TYPES
    for moment, emojis in (p.get("emoji_map") or {}).items():
        assert all((ROOT / "assets" / "emoji" / f"{e}.png").exists() for e in emojis)
    # Every moment type must find hooks in both languages.
    for moment in p["moment_types"]:
        for lang in ("en", "hinglish"):
            picked = engine.pick_templates(engine.load_library(cfg), moment_family(p, moment), lang, set(), {},
                                           random.Random(1), 3, set(p.get("avoid_words", [])))
            assert len(picked) == 3, (name, moment, lang)


def test_valorant_hooks_never_mention_gta_things(cfg):
    p = load_profile(cfg, "valorant")
    avoid = set(p["avoid_words"])
    for moment in p["moment_types"]:
        for seed in range(5):
            for t in engine.pick_templates(engine.load_library(cfg), moment_family(p, moment), "en", set(), {},
                                           random.Random(seed), 3, avoid):
                assert not set(re.findall(r"[a-z]+", t["text"].lower())) & avoid, t["text"]


def test_valorant_clip_end_to_end(cfg, tmp_path):
    cfg.data["profile"] = "valorant"
    sample = make_sample(tmp_path / "sample")
    clips = process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                          channel="valostreamer", platform="twitch", log=lambda *_: None)
    assert len(clips) == 1 and clips[0]["status"] == "review"
    profile = load_profile(cfg, "valorant")
    assert clips[0]["moment_type"] in profile["moment_types"]
    plan = json.loads(sqlite3.connect(cfg.path("paths.database", "")).execute("SELECT plan FROM clips").fetchone()[0])
    if plan["emoji"]:
        assert plan["emoji"]["name"] in profile["emoji_map"][clips[0]["moment_type"]]
    assert "#Valorant" in " ".join("#" + t for t in clips[0]["metadata"]["hashtags"])


def test_each_account_set_has_its_own_look(cfg):
    en = style_overrides(cfg, "en", 7)
    hi = style_overrides(cfg, "hinglish", 7)
    assert en["hooks.box_color"] != hi["hooks.box_color"]
    assert en == style_overrides(cfg, "en", 7)                      # same clip -> same look on re-render
    looks = {(style_overrides(cfg, "en", i)["edit.captions.highlight_color"],
              style_overrides(cfg, "en", i)["edit.captions.center_y"]) for i in range(20)}
    assert len(looks) > 5                                           # clips vary within the identity
    palette = cfg.get("styles.presets.bold.highlights")
    assert all(color in palette for color, _ in looks)


@pytest.mark.parametrize("language", ["en", "hinglish"])
def test_styled_captions_stay_in_the_safe_zone(cfg, language):
    safe = cfg.get("edit.safe_zone")
    for seed in range(15):
        styled = cfg.with_overrides(style_overrides(cfg, language, seed))
        y, h = captions.strip_geometry(styled)
        assert y >= safe["top"] and y + h <= styled.get("edit.height") - safe["bottom"]
        left, _, right, _ = captions.layout_line(["unbelievable", "clutch", "moment"], styled)["bbox"]
        assert left >= safe["left"] and right <= styled.get("edit.width") - safe["right"]



def test_each_stream_gets_its_games_profile(cfg):
    from clipstudio.core.profiles import game_tag, profile_for_game

    assert profile_for_game(cfg, "Grand Theft Auto V")["profile_file"] == "gta5"
    assert profile_for_game(cfg, "valorant")["profile_file"] == "valorant"          # case doesn't matter
    mc = profile_for_game(cfg, "Minecraft")
    assert mc["profile_file"] == "general" and mc["name"] == "Minecraft" and not mc["non_game"]
    assert mc["hashtags"]["en"][0] == "Minecraft"
    chat = profile_for_game(cfg, "Just Chatting")
    assert chat["non_game"] and "JustChatting" not in chat["hashtags"]["en"]
    assert profile_for_game(cfg, None)["name"] == "the stream"
    assert game_tag("Counter-Strike 2") == "CounterStrike2"


def test_non_game_streams_get_no_game_hooks(cfg):
    from clipstudio.core.profiles import profile_for_game

    fake = type("Fake", (), {"name": "fake"})()
    chat = profile_for_game(cfg, "Just Chatting")
    for seed in range(8):
        for h in engine.hooks_for_clip({"game": "Just Chatting"}, "funny_reaction", "en", fake, cfg, None, seed, chat):
            assert "Just Chatting" not in h.voice and "Just Chatting" not in h.text
    minecraft = profile_for_game(cfg, "Minecraft")
    voices = {h.voice for s in range(20) for h in engine.hooks_for_clip({"game": "Minecraft"}, "fail", "en", fake, cfg,
                                                                        None, s, minecraft)}
    assert any("Minecraft" in v for v in voices)            # real game names fill the {game} hooks
