"""Layouts: how a 16:9 stream becomes a 9:16 clip.

  blur_fill      whole frame in the middle over a blurred copy of itself
  center_crop    the middle of the gameplay fills the screen
  facecam_split  streamer's facecam on top, gameplay below

The facecam position is found by showing the AI ONE frame per channel and
remembering the answer in the database (no heavy face-tracking libraries).
"""
from __future__ import annotations

import json
import sqlite3

from ..core import ffmpeg
from ..core.config import Config
from ..core.llm import LLMError

FACECAM_PANEL_HEIGHT = 640     # top panel height in the facecam_split layout (of 1920)

FACECAM_SYSTEM = """You are looking at one frame from a gaming live stream.
Find the streamer's facecam: the rectangular webcam overlay showing the streamer's face.
Reply with JSON: has_facecam (true/false) and the box x, y, w, h as FRACTIONS of the frame
(x, y = top-left corner; 0-1). The box should tightly contain the whole webcam rectangle.
If there is no facecam, or you are not sure, set has_facecam to false and the numbers to 0."""

FACECAM_SCHEMA = {
    "type": "object",
    "properties": {"has_facecam": {"type": "boolean"}, "x": {"type": "number"}, "y": {"type": "number"},
                   "w": {"type": "number"}, "h": {"type": "number"}},
    "required": ["has_facecam", "x", "y", "w", "h"],
    "additionalProperties": False,
}


def valid_box(box: dict | None) -> bool:
    """A believable facecam: inside the frame, not tiny, not most of the screen."""
    if not box:
        return False
    x, y, w, h = (float(box.get(k, 0)) for k in ("x", "y", "w", "h"))
    return 0.06 <= w <= 0.6 and 0.06 <= h <= 0.7 and x >= 0 and y >= 0 and x + w <= 1.001 and y + h <= 1.001


def detect_facecam(video: str, t: float, provider, cfg: Config) -> dict | None:
    """Asks the strong model where the facecam is in the frame at time `t`."""
    frames = ffmpeg.extract_frames(video, [t], width=768)
    if not frames:
        return None
    try:
        result = provider.complete_json("find_facecam", "strong", FACECAM_SYSTEM, {"frame_time": round(t, 1)},
                                        FACECAM_SCHEMA, images=frames)
    except LLMError:
        return None
    box = {k: float(result[k]) for k in ("x", "y", "w", "h")}
    return box if result.get("has_facecam") and valid_box(box) else None


def facecam_for_channel(conn: sqlite3.Connection, channel: str, video: str, t: float,
                        provider, cfg: Config) -> dict | None:
    """Facecam box for a channel, looked up once and then remembered."""
    if provider.name == "fake" or not channel:
        return None                           # offline mode cannot see frames
    row = conn.execute("SELECT facecam FROM channel_layout WHERE channel = ?", (channel,)).fetchone()
    if row is not None:
        return json.loads(row["facecam"]) if row["facecam"] else None
    box = detect_facecam(video, t, provider, cfg)
    conn.execute("INSERT OR REPLACE INTO channel_layout (channel, facecam, created_at) VALUES (?, ?, strftime('%s','now'))",
                 (channel, json.dumps(box) if box else None))
    conn.commit()
    return box


def choose_layout(cfg: Config, facecam: dict | None) -> str:
    """Resolves 'auto' to a real layout."""
    wanted = cfg.get("edit.layout", "auto")
    if wanted == "auto":
        return "facecam_split" if valid_box(facecam) else cfg.get("edit.auto_layout_without_facecam", "blur_fill")
    if wanted == "facecam_split" and not valid_box(facecam):
        return "blur_fill"
    return wanted


def layout_filter(layout: str, width: int, height: int, facecam: dict | None = None,
                  focus: dict | None = None) -> str:
    """ffmpeg filters that turn the joined 16:9 video [vcat] into 9:16 [base].

    focus: {"crop_w": px, "x0": px, "cmd": path or None} for the "focus" layout -
    a wider-than-phone crop that follows the action (moved by sendcmd)."""
    if layout == "focus":
        f = focus or {}
        move = f"sendcmd=f='{f['cmd']}'," if f.get("cmd") else ""
        return (f"[vcat]split[bgsrc][fgsrc];"
                f"[bgsrc]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},boxblur=20:2[bg];"
                f"[fgsrc]{move}crop@focus=w={f.get('crop_w', 'ih*4/5')}:h=ih:x={f.get('x0', '(iw-ow)/2')}:y=0,"
                f"scale={width}:-2[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]")
    if layout == "center_crop":
        return f"[vcat]scale=-2:{height},crop={width}:{height}[base]"
    if layout == "blur_fill":
        return (f"[vcat]split[bgsrc][fgsrc];"
                f"[bgsrc]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},boxblur=20:2[bg];"
                f"[fgsrc]scale={width}:-2[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]")
    if layout == "facecam_split":
        top_h = FACECAM_PANEL_HEIGHT
        bottom_h = height - top_h
        x, y, w, h = (facecam[k] for k in ("x", "y", "w", "h"))
        return (f"[vcat]split[camsrc][gamesrc];"
                # Top: the facecam box, enlarged to fill the panel.
                f"[camsrc]crop=iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},"
                f"scale={width}:{top_h}:force_original_aspect_ratio=increase,crop={width}:{top_h}[top];"
                # Bottom: the middle of the gameplay at the panel's shape.
                f"[gamesrc]crop=ih*{width}/{bottom_h}:ih,scale={width}:{bottom_h}[bottom];"
                f"[top][bottom]vstack[base]")
    raise ValueError(f"Unknown layout '{layout}'")
