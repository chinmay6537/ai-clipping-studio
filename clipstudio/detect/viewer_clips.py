"""Viewer-made Twitch clips as a moment signal (adapted from OpenShorts
twitch_signals.py, MIT).

Gaming highlights are often a scream and no words, which transcripts miss -
but viewers clip them. Several viewers clipping the same minute is one of
the strongest "this was a moment" signals there is.
"""
from __future__ import annotations

from ..core.twitch import Helix, parse_time

# Where inside a viewer clip the moment usually sits. A clip is the stretch
# just before the viewer pressed "clip", so the moment is past the middle.
MOMENT_POSITION = 0.6


def heat_series(times: list[float], bucket: float, n: int, cap: int = 5) -> list[float]:
    """Number of viewer clips whose moment falls in each bucket (capped, so one
    mega-clipped moment does not drown everything else)."""
    heat = [0.0] * n
    for t in times:
        i = int(t // bucket)
        if 0 <= i < n:
            heat[i] = min(cap, heat[i] + 1)
    return heat


def vod_clip_times(helix: Helix, vod_id: str) -> list[float]:
    """Moment times (seconds into the VOD) of viewer clips made from this VOD."""
    video = helix.video(vod_id)
    if not video:
        return []
    created = parse_time(video["created_at"])
    clips = helix.clips(video["user_id"], created, created + 60 * 86400)
    return [float(c["vod_offset"]) + MOMENT_POSITION * float(c.get("duration", 30))
            for c in clips if str(c.get("video_id")) == str(vod_id) and c.get("vod_offset") is not None]


def live_clip_times(helix: Helix, broadcaster_id: str, since_wall: float, now_wall: float,
                    wall_origin: float) -> list[float]:
    """Moment times (seconds of our recording) of clips made while we watch.
    Live clips often have no vod_offset yet, so the creation time is used:
    the moment happened a little before the viewer pressed the button."""
    times = []
    for c in helix.clips(broadcaster_id, since_wall, now_wall, pages=2):
        created = parse_time(c["created_at"])
        duration = float(c.get("duration", 30))
        times.append(created - wall_origin - (1 - MOMENT_POSITION) * duration)
    return times
