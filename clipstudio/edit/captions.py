"""Word-by-word animated captions.

This ffmpeg build has no subtitle/text filters, so captions are drawn with
Pillow instead: one small transparent PNG "strip" per caption state (which
word is highlighted), and ffmpeg overlays the strips at the right times.
A side benefit: we know every pixel position, so the safe-zone guarantee
(captions never under the TikTok/Reels buttons) can be unit-tested.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..core.config import Config
from ..core.models import Word


@dataclass
class CaptionEvent:
    start: float          # clip time when this state appears
    end: float            # clip time when it disappears
    texts: list[str]      # the words on screen
    active: int           # index of the word being spoken (highlighted)


def group_words(words: list[Word], max_words: int, max_chars: int, max_gap: float) -> list[list[Word]]:
    """Splits the words into short groups shown together. A new group starts
    when the current one is full or the speaker pauses."""
    groups: list[list[Word]] = []
    current: list[Word] = []
    for w in words:
        chars = sum(len(x.text) for x in current) + len(current) + len(w.text)
        paused = bool(current) and w.start - current[-1].end > max_gap
        if current and (len(current) >= max_words or chars > max_chars or paused):
            groups.append(current)
            current = []
        current.append(w)
    if current:
        groups.append(current)
    return groups


def caption_events(groups: list[list[Word]], hold: float = 0.25) -> list[CaptionEvent]:
    """One event per spoken word. Each word stays highlighted until the next
    word starts; the last word of a group lingers briefly (`hold`) but never
    overlaps the next group."""
    events: list[CaptionEvent] = []
    for g, group in enumerate(groups):
        # Whisper attaches punctuation ("Okay," "jump."); captions read cleaner
        # without commas and full stops. Question and exclamation marks stay.
        texts = [w.text.strip().rstrip(".,;:") or w.text for w in group]
        next_group_start = groups[g + 1][0].start if g + 1 < len(groups) else None
        for i, w in enumerate(group):
            if i + 1 < len(group):
                end = group[i + 1].start
            else:
                end = w.end + hold
                if next_group_start is not None:
                    end = min(end, next_group_start)
            end = max(end, w.start + 0.04)          # always visible for at least a frame
            start = events[-1].end if events and events[-1].end > w.start else w.start
            if end > start:
                events.append(CaptionEvent(start, end, texts, i))
    return events


def load_font(cfg: Config, size: int, devanagari: bool = False) -> ImageFont.FreeTypeFont:
    """First font from the config list that exists on this machine. Hindi in
    Devanagari uses a Devanagari font with proper text shaping."""
    if devanagari:
        for path in cfg.get("edit.captions.devanagari_fonts", []) or []:
            if Path(path).exists():
                return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.RAQM)
    for path in cfg.get("edit.captions.fonts", []):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def needs_devanagari(texts: list[str]) -> bool:
    return any("\u0900" <= ch <= "\u097f" for t in texts for ch in t)


def layout_line(texts: list[str], cfg: Config) -> dict:
    """Decides font size and x-position of every word so the whole line fits
    inside the safe zone. Returns {"font", "xs", "widths", "bbox"} where bbox
    is (left, top, right, bottom) in full-frame pixels."""
    frame_w = int(cfg.get("edit.width", 1080))
    safe = cfg.get("edit.safe_zone", {"top": 220, "bottom": 420, "left": 60, "right": 160})
    stroke = int(cfg.get("edit.captions.stroke_width", 8))
    center_y = int(cfg.get("edit.captions.center_y", 1300))
    size = int(cfg.get("edit.captions.font_size", 92))
    if cfg.get("edit.captions.uppercase", True):
        texts = [t.upper() for t in texts]

    # Captions are centred on the frame; the widest allowed line keeps the
    # same distance from the centre on both sides, limited by the tighter side.
    half = min(frame_w / 2 - safe["left"], frame_w - safe["right"] - frame_w / 2)
    max_width = 2 * half - 2 * stroke

    devanagari = needs_devanagari(texts)
    while True:                       # shrink until the line fits (hard guarantee)
        font = load_font(cfg, size, devanagari)
        space = font.getlength(" ")
        widths = [font.getlength(t) for t in texts]
        total = sum(widths) + space * (len(texts) - 1)
        if total <= max_width or size <= 12:
            break
        size -= 4

    x = frame_w / 2 - total / 2
    xs = []
    for w in widths:
        xs.append(x)
        x += w + space
    ascent, descent = font.getmetrics()
    height = ascent + descent
    bbox = (frame_w / 2 - total / 2 - stroke, center_y - height / 2 - stroke,
            frame_w / 2 + total / 2 + stroke, center_y + height / 2 + stroke)
    return {"font": font, "texts": texts, "xs": xs, "widths": widths, "bbox": bbox, "height": height}


def strip_geometry(cfg: Config) -> tuple[int, int]:
    """(y position, height) of the caption strip on the full frame."""
    size = int(cfg.get("edit.captions.font_size", 92))
    stroke = int(cfg.get("edit.captions.stroke_width", 8))
    height = int(size * 1.6) + 2 * stroke
    height += height % 2
    y = int(cfg.get("edit.captions.center_y", 1300)) - height // 2
    return y, height


def render_strip(texts: list[str], active: int, cfg: Config) -> Image.Image:
    """Draws one caption state as a transparent strip the width of the frame."""
    frame_w = int(cfg.get("edit.width", 1080))
    strip_y, strip_h = strip_geometry(cfg)
    img = Image.new("RGBA", (frame_w, strip_h), (0, 0, 0, 0))
    if not texts:
        return img
    lay = layout_line(texts, cfg)
    draw = ImageDraw.Draw(img)
    stroke = int(cfg.get("edit.captions.stroke_width", 8))
    top = (strip_h - lay["height"]) / 2
    for i, (text, x) in enumerate(zip(lay["texts"], lay["xs"])):
        color = cfg.get("edit.captions.highlight_color", "#FFE600") if i == active \
            else cfg.get("edit.captions.text_color", "#FFFFFF")
        draw.text((x, top), text, font=lay["font"], fill=color,
                  stroke_width=stroke, stroke_fill=cfg.get("edit.captions.stroke_color", "#000000"))
    return img


def build_caption_track(words: list[Word], clip_duration: float, cfg: Config, work_dir: Path) -> Path | None:
    """Writes the PNG strips plus an ffmpeg 'concat' list that plays them
    like a slideshow in sync with the clip. Returns the list path, or None
    if there is nothing to caption."""
    groups = group_words(words,
                         int(cfg.get("edit.captions.max_words", 3)),
                         int(cfg.get("edit.captions.max_chars", 18)),
                         float(cfg.get("edit.captions.max_gap_seconds", 0.5)))
    events = caption_events(groups)
    if not events:
        return None
    work_dir.mkdir(parents=True, exist_ok=True)
    render_strip([], -1, cfg).save(work_dir / "cap_blank.png")

    lines = ["ffconcat version 1.0"]
    cursor = 0.0

    def add(name: str, duration: float):
        lines.append(f"file '{name}'")
        lines.append(f"duration {duration:.3f}")

    for n, ev in enumerate(events):
        if ev.start - cursor > 0.001:                  # nothing on screen between captions
            add("cap_blank.png", ev.start - cursor)
        name = f"cap_{n:04d}.png"
        render_strip(ev.texts, ev.active, cfg).save(work_dir / name)
        add(name, ev.end - ev.start)
        cursor = ev.end
    add("cap_blank.png", max(clip_duration - cursor, 0.04))
    lines.append("file 'cap_blank.png'")               # concat needs the last file repeated
    path = work_dir / "captions.ffconcat"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def render_credit(text: str, cfg: Config, out_path: Path) -> Path:
    """Small 'twitch.tv/name' credit image, placed top-left inside the safe zone."""
    font = load_font(cfg, int(cfg.get("edit.credit.font_size", 34)))
    width = int(font.getlength(text)) + 12
    ascent, descent = font.getmetrics()
    img = Image.new("RGBA", (width + (width % 2), ascent + descent + 12 + ((ascent + descent) % 2)), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((6, 6), text, font=font, fill="#FFFFFF", stroke_width=3, stroke_fill="#000000")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return out_path
