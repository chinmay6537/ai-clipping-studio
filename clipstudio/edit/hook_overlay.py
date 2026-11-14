"""Draws the on-screen hook (a bold text box shown for the first seconds)
and decides where it goes so it never covers a face, the captions or
platform UI (idea adapted from OpenShorts hook_placement.py, MIT).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from ..core.config import Config
from .captions import load_font, strip_geometry
from .layout import FACECAM_PANEL_HEIGHT


def wrap_lines(text: str, font, max_width: float) -> list[str]:
    """Greedy word wrap."""
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and font.getlength(trial) > max_width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


def render_hook(text: str, cfg: Config, out_path: Path) -> tuple[Path, int, int]:
    """Renders the hook as a rounded box with centred text. Returns (path, width, height).
    The box is never wider than the horizontal safe zone."""
    frame_w = int(cfg.get("edit.width", 1080))
    safe = cfg.get("edit.safe_zone", {"top": 220, "bottom": 420, "left": 60, "right": 160})
    size = int(cfg.get("hooks.font_size", 76))
    pad = int(cfg.get("hooks.box_padding", 28))
    half = min(frame_w / 2 - safe["left"], frame_w - safe["right"] - frame_w / 2)
    max_box = int(2 * half)
    if cfg.get("hooks.uppercase", True):
        text = text.upper()

    while True:                                       # shrink until it fits in 3 lines
        font = load_font(cfg, size)
        lines = wrap_lines(text, font, max_box - 2 * pad)
        widest = max((font.getlength(line) for line in lines), default=0)
        if (len(lines) <= 3 and widest <= max_box - 2 * pad) or size <= 28:
            break
        size -= 4

    ascent, descent = font.getmetrics()
    line_h = ascent + descent + 6
    box_w = min(max_box, int(widest) + 2 * pad)
    box_h = line_h * len(lines) + 2 * pad
    box_w += box_w % 2
    box_h += box_h % 2
    img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, box_w - 1, box_h - 1), radius=24, fill=cfg.get("hooks.box_color", "#FFFFFF"))
    for i, line in enumerate(lines):
        x = (box_w - font.getlength(line)) / 2
        draw.text((x, pad + i * line_h), line, font=font, fill=cfg.get("hooks.text_color", "#111111"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return out_path, box_w, box_h


def hook_position(layout: str, box_w: int, box_h: int, cfg: Config) -> tuple[int, int]:
    """Top-left corner for the hook box.

    - facecam_split: the face fills the top panel, so the hook sits just
      BELOW it, over the top of the gameplay.
    - other layouts: near the top of the safe zone (below the credit line).
    Always above the caption strip and inside the safe zone."""
    frame_w = int(cfg.get("edit.width", 1080))
    safe = cfg.get("edit.safe_zone", {"top": 220, "bottom": 420, "left": 60, "right": 160})
    caption_top, _ = strip_geometry(cfg)
    if layout == "facecam_split":
        y = FACECAM_PANEL_HEIGHT + 24
    else:
        y = safe["top"] + 80
    y = min(y, caption_top - box_h - 20)              # never touch the captions
    y = max(y, safe["top"])
    x = (frame_w - box_w) // 2
    return x, y
