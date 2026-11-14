"""Punch-ins: quick pushes toward the centre of the frame on loud moments
(adapted from OpenShorts punch_in.py, MIT). A static crop is the most
"unedited" look; a push that snaps in fast and eases out slowly reads as
hand-edited.

How it works: for every frame we compute a zoom factor (1.0 = no zoom) and
turn it into a crop box. ffmpeg's `sendcmd` filter feeds those boxes to the
`crop` filter at the right times, and `scale` blows the crop back up.
"""
from __future__ import annotations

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


def write_sendcmd(times: list[float], duration: float, fps: int, width: int, height: int,
                  max_zoom: float, out_path: Path) -> Path | None:
    """Writes the per-frame crop commands for ffmpeg. Returns None if there
    are no punch-ins."""
    if not times:
        return None
    lines, last = [], (width, height)
    for n in range(int(duration * fps) + 1):
        t = n / fps
        z = zoom_at(t, times, max_zoom)
        w = int(width / z) // 2 * 2                      # even numbers keep the encoder happy
        h = int(height / z) // 2 * 2
        if (w, h) != last:
            x, y = (width - w) // 2, (height - h) // 2   # stay centred: push in, do not pan
            lines.append(f"{t:.4f} crop@punch w {w}, crop@punch h {h}, crop@punch x {x}, crop@punch y {y};")
            last = (w, h)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
