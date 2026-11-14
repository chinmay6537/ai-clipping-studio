"""Punch-ins: quick pushes toward the centre of the frame on loud moments
(adapted from OpenShorts punch_in.py, MIT). A static crop is the most
"unedited" look; a push that snaps in fast and eases out slowly reads as
hand-edited.

How it works: for every frame we compute a zoom factor (1.0 = no zoom) and
turn it into a crop box. ffmpeg's `sendcmd` filter feeds those boxes to the
`crop` filter at the right times, and `scale` blows the crop back up.
"""
from __future__ import annotations

import math
from pathlib import Path

RISE, HOLD, FALL = 0.20, 0.90, 0.60      # seconds: fast in, hold, slow out


def _ease(x: float) -> float:
    """Smoothstep: 0 -> 1 with soft start and end."""
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def emphasis_times(envelope: list[float], step: float, payoff: float | None,
                   min_gap: float = 4.0, prominence: float = 0.6, start_after: float = 1.5) -> list[float]:
    """Picks the moments worth a punch-in from a loudness envelope (dB per
    `step` seconds of the finished clip).

    A moment qualifies when it is louder than baseline + prominence x
    (peak - baseline). Loudest moments are taken first, keeping `min_gap`
    seconds between punches. The payoff always gets one."""
    times: list[float] = []
    if payoff is not None and payoff >= start_after:
        times.append(payoff)
    if envelope:
        ordered = sorted(envelope)
        baseline, peak = ordered[len(ordered) // 2], ordered[-1]
        threshold = baseline + (peak - baseline) * prominence
        if peak - baseline >= 3.0:                       # flat audio: nothing to emphasise
            for i in sorted(range(len(envelope)), key=lambda k: envelope[k], reverse=True):
                t = i * step
                if envelope[i] < threshold:
                    break
                if t >= start_after and all(abs(t - other) >= min_gap for other in times):
                    times.append(t)
    return sorted(times)


def zoom_at(t: float, times: list[float], max_zoom: float) -> float:
    """Zoom factor at clip time `t`. Overlapping punches take the larger value."""
    amount = 0.0
    for p in times:
        dt = t - p
        if 0 <= dt < RISE:
            amount = max(amount, _ease(dt / RISE))
        elif RISE <= dt < RISE + HOLD:
            amount = 1.0
        elif RISE + HOLD <= dt < RISE + HOLD + FALL:
            amount = max(amount, 1 - _ease((dt - RISE - HOLD) / FALL))
    return 1.0 + (max_zoom - 1.0) * amount


SHAKE_SECONDS, SHAKE_ZOOM, SHAKE_PIXELS = 0.4, 1.06, 18


def shake_offset(t: float, shakes: list[float]) -> tuple[int, int]:
    """A quick, decaying jitter (in pixels) right after each shake time."""
    for s in shakes:
        dt = t - s
        if 0 <= dt < SHAKE_SECONDS:
            amp = SHAKE_PIXELS * (1 - dt / SHAKE_SECONDS)
            return int(round(amp * math.sin(dt * 95))), int(round(amp * math.cos(dt * 71)))
    return 0, 0


def write_sendcmd(times: list[float], duration: float, fps: int, width: int, height: int,
                  max_zoom: float, out_path: Path, shakes: list[float] | None = None) -> Path | None:
    """Writes the per-frame crop commands for ffmpeg. Returns None if there
    are no punch-ins or shakes."""
    shakes = shakes or []
    if not times and not shakes:
        return None
    lines, last = [], (width, height, 0, 0)
    for n in range(int(duration * fps) + 1):
        t = n / fps
        z = zoom_at(t, times, max_zoom)
        dx, dy = shake_offset(t, shakes)
        if dx or dy:
            z = max(z, SHAKE_ZOOM)                       # a shake needs a little room around the crop
        w = int(width / z) // 2 * 2                      # even numbers keep the encoder happy
        h = int(height / z) // 2 * 2
        x = min(max((width - w) // 2 + dx, 0), width - w)   # centred push; the shake nudges it
        y = min(max((height - h) // 2 + dy, 0), height - h)
        if (w, h, x, y) != last:
            lines.append(f"{t:.4f} crop@punch w {w}, crop@punch h {h}, crop@punch x {x}, crop@punch y {y};")
            last = (w, h, x, y)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
