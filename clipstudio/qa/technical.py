"""Technical QA: checks the rendered file itself before anyone sees it."""
from __future__ import annotations

from pathlib import Path

from ..core import ffmpeg
from ..core.config import Config


def check_clip(path: Path, cfg: Config, cold_open: bool = False) -> dict:
    """Returns {"passed": bool, "checks": {name: {"ok": bool, "value": ...}}}."""
    info = ffmpeg.probe(str(path))
    min_len = float(cfg.get("story.min_seconds", 15))
    max_len = float(cfg.get("story.max_seconds", 45))
    if cold_open:
        max_len += float(cfg.get("story.cold_open_seconds", 1.0))
    checks = {
        "resolution": {"ok": info["width"] == cfg.get("edit.width", 1080)
                             and info["height"] == cfg.get("edit.height", 1920),
                       "value": f'{info["width"]}x{info["height"]}'},
        "fps": {"ok": abs(info["fps"] - cfg.get("edit.fps", 30)) < 1, "value": round(info["fps"], 2)},
        # One second of slack either way: cuts snap to word boundaries.
        "length": {"ok": min_len - 1 <= info["duration"] <= max_len + 1, "value": round(info["duration"], 2)},
        "has_audio": {"ok": info["has_audio"], "value": info["has_audio"]},
    }
    return {"passed": all(c["ok"] for c in checks.values()), "checks": checks}
