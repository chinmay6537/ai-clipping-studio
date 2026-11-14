"""Variety engine: each account set gets its own visual identity, and every
clip gets a little randomness on top, so no two clips share one template
feel (platforms down-rank channels that look mass-produced).

A style preset sets the caption font and colours and the hook box look.
Per clip (seeded by the clip id, so a re-render looks the same) it varies
the highlight colour from the preset's palette and nudges the caption
height a little.
"""
from __future__ import annotations

import random
from pathlib import Path

from ..core.config import Config


def style_name(cfg: Config, language: str) -> str:
    return (cfg.get("styles.account_sets", {}) or {}).get(language) or "bold"


def style_overrides(cfg: Config, language: str, seed: int, preset_name: str | None = None) -> dict:
    """Dotted config overrides for one clip's look. `preset_name` overrides
    the account set's preset (quick fix: "try another caption style")."""
    presets = cfg.get("styles.presets", {}) or {}
    preset = presets.get(preset_name or style_name(cfg, language))
    if not preset or not cfg.get("styles.enabled", True):
        return {}
    rng = random.Random(f"{language}:{seed}")
    out: dict = {}
    fonts = [f for f in preset.get("fonts", []) if Path(f).exists()]
    if fonts:
        out["edit.captions.fonts"] = fonts + list(cfg.get("edit.captions.fonts", []) or [])
    for src, dst in (("text", "edit.captions.text_color"), ("stroke", "edit.captions.stroke_color"),
                     ("font_size", "edit.captions.font_size"), ("uppercase", "edit.captions.uppercase"),
                     ("hook_box", "hooks.box_color"), ("hook_text", "hooks.text_color"),
                     ("hook_font_size", "hooks.font_size")):
        if src in preset:
            out[dst] = preset[src]
    if "uppercase" in preset:
        out["hooks.uppercase"] = preset["uppercase"]
    palette = preset.get("highlights") or []
    if palette:
        out["edit.captions.highlight_color"] = rng.choice(palette)
    jitter = int(cfg.get("styles.caption_height_jitter", 50))
    if jitter:
        base = int(cfg.get("edit.captions.center_y", 1300))
        out["edit.captions.center_y"] = base + rng.randint(-jitter, jitter)
    return out
