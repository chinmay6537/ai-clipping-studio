"""Which game profile fits a stream.

Each stream gets the profile of the game it is playing:
  - a game with its own profile file (gta6.yaml, valorant.yaml, ...) uses it
    (matched on twitch_category / kick_category / aliases)
  - any other game uses general.yaml with the real game name filled in
    (so hooks say "every Minecraft player..." and #Minecraft is added)
  - non-game categories (Just Chatting, IRL, Music...) use general.yaml and
    skip hooks that talk about "the game"
"""
from __future__ import annotations

import copy
import re
from functools import lru_cache
from pathlib import Path

import yaml

from .config import Config

NON_GAME = {"just chatting", "irl", "talk shows & podcasts", "music", "asmr", "art", "travel & outdoors",
            "food & drink", "makers & crafting", "special events", "science & technology", "software and game development",
            "fitness & health", "sports", "chess", "pools, hot tubs, and beaches", "beauty & body art"}


@lru_cache(maxsize=64)
def _read(path: str, mtime: float) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def _all_profiles(cfg: Config) -> dict[str, dict]:
    out = {}
    for path in sorted((cfg.root / "profiles").glob("*.yaml")):
        out[path.stem] = _read(str(path), path.stat().st_mtime)
    return out


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def game_tag(game: str) -> str:
    """'Grand Theft Auto V' -> 'GrandTheftAutoV' (a hashtag without the #)."""
    return "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", game or ""))[:40]


def profile_for_game(cfg: Config, game: str | None) -> dict:
    """The profile to use for a stream playing `game` (None/empty = unknown)."""
    profiles = _all_profiles(cfg)
    wanted = _key(game or "")
    if wanted:
        for name, p in profiles.items():
            names = [p.get("twitch_category"), p.get("kick_category"), p.get("name"), *(p.get("aliases") or [])]
            if wanted in {_key(n) for n in names if n}:
                return copy.deepcopy(p) | {"profile_file": name}
    base = copy.deepcopy(profiles.get("general") or profiles.get(cfg.get("profile", "general"), {}))
    base["profile_file"] = "general"
    if game:
        base["name"] = game
        base["non_game"] = _key(game) in {_key(n) for n in NON_GAME}
        tag = game_tag(game)
        if tag and not base["non_game"]:
            for language, tags in (base.get("hashtags") or {}).items():
                base["hashtags"][language] = [tag] + [t for t in tags if t.lower() != tag.lower()]
    return base
