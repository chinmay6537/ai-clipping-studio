"""Loads config.yaml, the game profile and .env secrets."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

# Project folder (two levels up from clipstudio/core/config.py).
ROOT = Path(__file__).resolve().parents[2]


class Config:
    """Thin wrapper around the YAML dict with dotted-path lookups.

    Example:  cfg.get("detect.chat.weight", 1.0)
    """

    def __init__(self, data: dict, root: Path = ROOT):
        self.data = data
        self.root = root

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for key in dotted.split("."):
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def with_overrides(self, overrides: dict) -> "Config":
        """A copy with some dotted keys changed, e.g. a campaign's length rules:
        cfg.with_overrides({"story.max_seconds": 30})"""
        import copy

        data = copy.deepcopy(self.data)
        for dotted, value in overrides.items():
            node = data
            keys = dotted.split(".")
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = value
        return Config(data, self.root)

    def path(self, dotted: str, default: str) -> Path:
        """Returns a folder/file path from the config, made absolute."""
        p = Path(self.get(dotted, default))
        return p if p.is_absolute() else self.root / p


def load_config(path: str | Path | None = None, overrides: dict | None = None) -> Config:
    """Reads config.yaml (and .env). `overrides` lets tests change values,
    using dotted keys: {"llm.provider": "fake"}."""
    load_dotenv(ROOT / ".env")
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    for dotted, value in (overrides or {}).items():
        node = data
        keys = dotted.split(".")
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = value
    # What the learning loop changed (data/learned.yaml) goes on top.
    learning = data.get("learning", {}) or {}
    learned = Path(learning.get("file", "data/learned.yaml"))
    learned = learned if learned.is_absolute() else ROOT / learned
    if learning.get("enabled", True) and learned.exists():
        extra = yaml.safe_load(learned.read_text(encoding="utf-8")) or {}
        extra.pop("_why", None)
        _deep_merge(data, extra)
    return Config(data)


def _deep_merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def load_profile(cfg: Config, name: str | None = None) -> dict:
    """Reads the game profile YAML named in config.yaml (or `name`)."""
    name = name or cfg.get("profile", "general")
    data = yaml.safe_load((cfg.root / "profiles" / f"{name}.yaml").read_text(encoding="utf-8")) or {}
    data["profile_file"] = name
    return data


def moment_family(profile: dict | None, moment_type: str) -> list[str]:
    """The moment type plus the library types it maps to in this game's
    profile (e.g. VALORANT 'clutch' -> GTA-tagged 'heist_win', 'stunt')."""
    mapped = ((profile or {}).get("hook_moment_map", {}) or {}).get(moment_type, [])
    return [moment_type] + [m for m in mapped if m != moment_type]
