"""Sound effects, made from scratch with ffmpeg's tone and noise generators.

Generated sounds are 100% royalty-free (nobody else owns them), so they are
safe on every platform. To use your own royalty-free sounds instead, drop a
file named like the effect (e.g. `impact.wav`) into assets/sfx/.

  whoosh  - soft air sweep when the hook appears
  rewind  - quick tape-rewind chirp after the cold-open teaser
  impact  - deep hit on the payoff / freeze frame
  pop     - short bubble pop when an emoji appears
"""
from __future__ import annotations

from pathlib import Path

from ..core import ffmpeg
from ..core.config import Config

RECIPES = {
    # Each recipe: ffmpeg input arguments + a filter that shapes them into the sound.
    "whoosh": (["-f", "lavfi", "-i", "anoisesrc=d=0.5:c=pink:a=0.8:r=48000"],
               "highpass=f=300,lowpass=f=4000,afade=t=in:d=0.22,afade=t=out:st=0.22:d=0.28,volume=0.9"),
    "rewind": (["-f", "lavfi", "-i", "aevalsrc='0.6*sin(2*PI*(1800-4200*t)*t)':s=48000:d=0.32"],
               "tremolo=f=28:d=0.7,afade=t=out:st=0.2:d=0.12"),
    "impact": (["-f", "lavfi", "-i", "aevalsrc='0.9*sin(2*PI*(90-55*t)*t)*exp(-5*t)':s=48000:d=0.8",
                "-f", "lavfi", "-i", "anoisesrc=d=0.12:c=brown:a=0.9:r=48000"],
               None),
    "pop": (["-f", "lavfi", "-i", "aevalsrc='0.7*sin(2*PI*(500+3500*t)*t)*exp(-28*t)':s=48000:d=0.14"],
            "afade=t=out:st=0.08:d=0.06"),
}
IMPACT_GRAPH = "[0:a]volume=1.4[low];[1:a]lowpass=f=900,afade=t=out:d=0.12[hit];[low][hit]amix=inputs=2:normalize=0"


def sfx_path(name: str, cfg: Config) -> Path | None:
    """Path to the sound: your own file in assets/sfx/ if present, otherwise a
    generated one (made once, then cached in data/sfx/)."""
    for ext in (".wav", ".mp3", ".m4a"):
        own = cfg.root / "assets" / "sfx" / f"{name}{ext}"
        if own.exists():
            return own
    if name not in RECIPES:
        return None
    out = cfg.path("paths.sfx", "data/sfx") / f"{name}.wav"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    inputs, shaping = RECIPES[name]
    if name == "impact":
        ffmpeg.run([*inputs, "-filter_complex", IMPACT_GRAPH, "-ac", "2", str(out)])
    else:
        ffmpeg.run([*inputs, "-af", shaping, "-ac", "2", str(out)])
    return out
