"""Action tracking for the "focus" layout: finds where the motion is in each
moment of the gameplay, so the crop follows the action instead of sitting
still (a static crop is the most "unedited" look).

How: tiny grey frames (160x90, 5 per second) -> difference between frames ->
how much changed in each column -> the centre of that change. The path is
then smoothed and speed-limited so the camera glides instead of jumping.
"""
from __future__ import annotations

import numpy as np

from ..core import ffmpeg

SAMPLE_FPS = 5
SMALL_W, SMALL_H = 160, 90


def motion_centres(video: str, start: float, end: float) -> list[tuple[float, float | None]]:
    """[(seconds from `start`, horizontal centre of motion 0..1 or None if nothing moved)]."""
    raw = ffmpeg.run(["-ss", f"{max(start, 0):.3f}", "-t", f"{max(end - start, 0.2):.3f}", "-i", str(video),
                      "-an", "-vf", f"fps={SAMPLE_FPS},scale={SMALL_W}:{SMALL_H},format=gray",
                      "-f", "rawvideo", "-"], capture_stdout=True)
    frames = np.frombuffer(raw, dtype=np.uint8)
    n = len(frames) // (SMALL_W * SMALL_H)
    if n < 2:
        return []
    frames = frames[: n * SMALL_W * SMALL_H].reshape(n, SMALL_H, SMALL_W).astype(np.int16)
    # Ignore the top and bottom bands, where HUDs, minimaps and stream overlays live.
    band = frames[:, int(SMALL_H * 0.12): int(SMALL_H * 0.80), :]
    out = [(0.0, None)]
    columns = np.arange(SMALL_W) + 0.5
    for i in range(1, n):
        energy = np.abs(band[i] - band[i - 1]).sum(axis=0).astype(np.float64)
        energy = np.maximum(energy - np.median(energy), 0) ** 2      # keep the strongest motion only
        total = energy.sum()
        centre = float((energy * columns).sum() / total / SMALL_W) if total > 1e3 else None
        out.append((i / SAMPLE_FPS, centre))
    return out


def smooth_path(samples: list[tuple[float, float | None]], max_speed: float = 0.22,
                follow: float = 0.35) -> list[tuple[float, float]]:
    """Turns noisy centres into a gliding camera path (0..1 of the frame width).

    follow     how strongly each step moves toward the new target (0..1)
    max_speed  the most the centre may move per second (fraction of the width)
    """
    path, current, last_t = [], 0.5, 0.0
    target = 0.5
    for t, centre in samples:
        if centre is not None:
            target = centre
        dt = max(t - last_t, 1e-3)
        step = (target - current) * follow
        limit = max_speed * dt
        current += max(-limit, min(limit, step))
        path.append((round(t, 3), round(current, 4)))
        last_t = t
    return path


def clip_focus_path(plan, video: str) -> list[list[float]]:
    """Camera path for a whole clip in clip time (before any freeze frame):
    [[seconds, centre 0..1], ...] covering every kept segment."""
    path: list[list[float]] = []
    offset = 0.0
    for seg in plan.segments:
        a, b = max(0.0, seg.start - plan.source_offset), seg.end - plan.source_offset
        if b - a > 0.05:
            try:
                for t, c in smooth_path(motion_centres(video, a, b)):
                    path.append([round(offset + t, 3), c])
            except ffmpeg.FFmpegError:
                pass
        offset += seg.duration
    return path
