"""Meme edits: the small effects that make a clip look hand-edited.

  speed ramp    - the last second or two before the payoff plays ~1.6x faster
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
    plan.ramp_start, plan.ramp_end, plan.ramp_speed = None, None, 1.0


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
        plan.shake_times = [round(peak, 3)]

    # Speed ramp: the second or two before the payoff plays faster, then normal
    # speed hits on the payoff. Only where little is said (sped-up talk is hard to follow).
    if cfg.get("edit.meme.speed_ramp", True):
        span = float(cfg.get("edit.meme.ramp_seconds", 1.8))
        start, end = peak - span, peak - 0.15
        teaser_end = plan.segments[0].duration if plan.cold_open and plan.segments else 0.0
        words_inside = sum(1 for w in plan.words if w.end > start and w.start < end)
        if start >= teaser_end + 0.5 and words_inside <= int(cfg.get("edit.meme.ramp_max_words", 3)):
            plan.ramp_start, plan.ramp_end = round(start, 3), round(end, 3)
            plan.ramp_speed = float(cfg.get("edit.meme.ramp_speed", 1.6))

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


def ramp_time(t: float, plan: ClipPlan) -> float:
    """Clip time -> time after the speed ramp (before the freeze)."""
    a, b, speed = plan.ramp_start, plan.ramp_end, plan.ramp_speed
    if a is None or b is None or speed <= 1 or t <= a:
        return t
    if t < b:
        return a + (t - a) / speed
    return t - (b - a) * (1 - 1 / speed)


def to_final_time(t: float, plan: ClipPlan) -> float:
    """Clip time (as planned) -> time in the rendered video (after ramp and freeze)."""
    out = ramp_time(t, plan)
    if plan.freeze_at is not None and t > plan.freeze_at + 1e-6:
        out += plan.freeze_seconds
    return out


def shake_final_times(plan: ClipPlan) -> list[float]:
    """A shake on the payoff starts when the freeze frame lets go."""
    out = []
    for t in plan.shake_times:
        f = to_final_time(t, plan)
        if plan.freeze_at is not None and abs(t - plan.freeze_at) < 1e-3:
            f += plan.freeze_seconds
        out.append(round(f, 3))
    return out


def count_events(plan: ClipPlan) -> int:
    """How many meme edits the clip has (for the originality checklist)."""
    return (1 if plan.freeze_at is not None else 0) + (1 if plan.shake_times else 0) + \
        (1 if plan.emoji else 0) + (1 if plan.sfx else 0) + (1 if plan.ramp_start is not None else 0)
