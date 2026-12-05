"""Auto-discovery: which streams in the game's Twitch category should we watch?

Filters: language, viewer range, blocklist, watchlist-only mode. Priority:
watchlist (e.g. campaign streamers) first, then by viewer count.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core.config import Config
from ..core.twitch import Helix


@dataclass
class LiveStream:
    platform: str
    channel: str
    viewers: int
    language: str          # the platform's language code, e.g. "en", "hi"
    title: str = ""
    priority: float = 0.0
    game: str = ""         # what the stream is playing (Twitch category name)


def clip_language(cfg: Config, platform_language: str) -> str:
    """Twitch 'hi' -> our 'hinglish' account set, 'en' -> 'en'."""
    mapping = cfg.get("watch.language_map", {"en": "en", "hi": "hinglish"}) or {}
    return mapping.get(platform_language, "en")


def rank(cfg: Config, streams: list[LiveStream]) -> list[LiveStream]:
    """Applies the filters and sorts best first."""
    watchlist = {c.lower() for c in cfg.get("watch.watchlist", []) or []}
    blocklist = {c.lower() for c in cfg.get("watch.blocklist", []) or []}
    min_viewers = int(cfg.get("watch.min_viewers", 0))
    max_viewers = int(cfg.get("watch.max_viewers", 0) or 0)
    watchlist_only = bool(cfg.get("watch.watchlist_only", False))
    kept = []
    for s in streams:
        name = s.channel.lower()
        if name in blocklist:
            continue
        on_list = name in watchlist
        if watchlist_only and not on_list:
            continue
        if not on_list and (s.viewers < min_viewers or (max_viewers and s.viewers > max_viewers)):
            continue
        s.priority = (1_000_000_000 if on_list else 0) + s.viewers
        kept.append(s)
    return sorted(kept, key=lambda s: s.priority, reverse=True)


def discovery_categories(cfg: Config, profile: dict) -> list[str]:
    """A game picked with --profile -> just that category. Otherwise watch.categories
    ("*" = every category: the biggest streams on Twitch in your languages)."""
    if profile.get("twitch_category") and profile.get("profile_file", "general") != "general":
        return [profile["twitch_category"]]
    return list(cfg.get("watch.categories", ["*"]) or ["*"])


def discover_twitch(cfg: Config, profile: dict, helix: Helix) -> list[LiveStream]:
    languages = cfg.get("watch.languages", ["en", "hi"]) or []
    excluded = {c.lower() for c in cfg.get("watch.exclude_categories", []) or []}
    raw: list[dict] = []
    for category in discovery_categories(cfg, profile):
        if category == "*":
            raw += helix.live_streams(None, languages)
            continue
        game_id = helix.game_id(category)
        if not game_id:
            raise RuntimeError(f"Twitch has no category named '{category}' (check watch.categories / profiles)")
        raw += helix.live_streams(game_id, languages)
    seen, streams = set(), []
    for s in raw:
        login = s["user_login"].lower()
        if login in seen or (s.get("game_name") or "").lower() in excluded:
            continue
        seen.add(login)
        streams.append(LiveStream("twitch", s["user_login"], int(s.get("viewer_count", 0)), s.get("language", ""),
                                  s.get("title", ""), game=s.get("game_name", "")))
    return rank(cfg, streams)
