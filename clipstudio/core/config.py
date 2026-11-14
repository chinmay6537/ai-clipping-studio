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
    return Config(data)


def load_profile(cfg: Config, name: str | None = None) -> dict:
    """Reads the game profile YAML named in config.yaml (or `name`)."""
    name = name or cfg.get("profile", "gta6")
    return yaml.safe_load((cfg.root / "profiles" / f"{name}.yaml").read_text(encoding="utf-8"))
