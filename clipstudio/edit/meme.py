"""Meme edits: the small effects that make a clip look hand-edited.

  freeze frame  - the picture holds for ~0.6 s right at the payoff
  impact SFX    - a deep hit on the freeze
  shake         - a short camera shake on the payoff
  emoji pop     - an emoji matching the moment pops up at the payoff
  whoosh/rewind - on the hook's entrance and after the cold-open teaser

All of it is planned as data on the ClipPlan (times in the clip's own
timeline, before the freeze is inserted); the renderer turns it into ffmpeg
filters. Emoji are Noto Emoji images (Apache 2.0) in assets/emoji/.
"""
from __future__ import annotations

import random

from ..core.config import Config
from ..core.models import ClipPlan

EMOJI_FOR = {
    "police_chase": ["siren", "scream"],
    "heist_fail": ["skull", "cry"],
    "heist_win": ["trophy", "fire"],
    "glitch_or_bug": ["mindblown", "flushed"],
    "npc_chaos": ["laugh", "skull"],
    "stunt": ["fire", "mindblown"],
    "crash_or_explosion": ["scream", "skull"],
    "funny_reaction": ["laugh", "cry"],
    "rage": ["cry", "skull"],
    "discovery_or_easter_egg": ["eyes", "flushed"],
}


def clear(plan: ClipPlan) -> None:
    plan.sfx, plan.shake_times, plan.emoji = [], [], None
    plan.freeze_at, plan.freeze_seconds = None, 0.0


def plan_memes(cfg: Config, plan: ClipPlan, seed: int = 0, profile: dict | None = None) -> None:
    """Decides the meme edits for a clip (in place). Called again after every
    quick fix, because trims move the payoff."""
    clear(plan)
    if not cfg.get("edit.meme.enabled", True) or not plan.memes:
        return
    rng = random.Random(seed)
    peak = plan.peak_clip_time
    gain = float(cfg.get("edit.meme.sfx_gain", 0.6))
    freeze_types = cfg.get("edit.meme.freeze_moments", list(EMOJI_FOR)) or []
    near_end = peak > plan.duration - 0.8                # no room to hold after the payoff

    from ..core.config import moment_family
    family = moment_family(profile, plan.moment_type)
    if any(t in freeze_types for t in family) and peak > 1.5 and not near_end:
        plan.freeze_at = round(peak, 3)
        plan.freeze_seconds = float(cfg.get("edit.meme.freeze_seconds", 0.6))
    if cfg.get("edit.meme.shake", True) and peak > 1.0:
        plan.shake_times = [round(peak + (plan.freeze_seconds if plan.freeze_at is not None else 0.0), 3)]

    if cfg.get("edit.meme.emoji", True):
        choices = ((profile or {}).get("emoji_map", {}) or {}).get(plan.moment_type) \
            or next((EMOJI_FOR[t] for t in family if t in EMOJI_FOR), ["flushed"])
        options = [e for e in choices if (cfg.root / "assets" / "emoji" / f"{e}.png").exists()]
        if options and peak > 1.0:
            # Exactly on the payoff: with a freeze frame it pops while the picture holds.
            plan.emoji = {"name": rng.choice(options), "t": round(peak, 3), "seconds": 1.3,
                          "side": rng.choice(["left", "right"])}

    if cfg.get("edit.meme.sfx", True):
        if plan.hook_text:
            plan.sfx.append({"t": 0.0, "name": "whoosh", "gain": gain * 0.7})
        if plan.cold_open and plan.segments:
            plan.sfx.append({"t": round(plan.segments[0].duration, 3), "name": "rewind", "gain": gain})
        if peak > 1.0:
            plan.sfx.append({"t": round(peak, 3), "name": "impact", "gain": gain})
        if plan.emoji:
            plan.sfx.append({"t": plan.emoji["t"], "name": "pop", "gain": gain * 0.8})


def to_final_time(t: float, plan: ClipPlan) -> float:
    """Clip time before the freeze -> time in the rendered video."""
    if plan.freeze_at is not None and t > plan.freeze_at + 1e-6:
        return t + plan.freeze_seconds
    return t


def count_events(plan: ClipPlan) -> int:
    """How many meme edits the clip has (for the originality checklist)."""
    return (1 if plan.freeze_at is not None else 0) + (1 if plan.shake_times else 0) + \
        (1 if plan.emoji else 0) + (1 if plan.sfx else 0)
