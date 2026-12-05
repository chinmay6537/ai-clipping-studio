"""Plain data classes shared by every stage of the pipeline.

Keeping these in one small file means each module (detect, story, edit...)
talks to the others through the same simple shapes.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ChatMessage:
    """One chat message, normalised so Twitch / Kick / YouTube all look the same."""
    t: float            # seconds since the start of the stream or video
    user: str
    text: str
    platform: str = "twitch"


@dataclass
class Word:
    """One spoken word with timing (from Whisper)."""
    start: float
    end: float
    text: str


@dataclass
class Candidate:
    """A window of the stream that might be a clip. Every candidate is stored,
    including rejected ones, so thresholds can be tuned later."""
    start: float
    end: float
    peak: float                      # the second where the signals were strongest
    score: float                     # combined detection score
    signals: dict = field(default_factory=dict)   # e.g. {"chat_z": 4.1, "audio_z": 2.0}
    cheap_score: float | None = None              # 0-100 from the cheap AI pass
    virality: float | None = None                 # 0-100 from the strong AI pass
    moment_type: str = ""
    why: str = ""
    keep: bool = False
    db_id: int | None = None
    # Where the footage lives. Times above are always STREAM time; for live
    # streams and VODs the footage is a short window file that starts at
    # `offset` seconds of stream time (offline files: offset 0).
    video: str = ""
    offset: float = 0.0


@dataclass
class Segment:
    """A piece of the source video that survives into the final cut."""
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class ClipPlan:
    """Everything the renderer needs to build one clip."""
    source: str                      # path to the source video
    segments: list[Segment]          # in playback order (a cold-open teaser comes first)
    words: list[Word]                # caption words, already re-timed to clip time
    peak_clip_time: float            # where the payoff lands in the finished clip
    credit: str = ""                 # e.g. "twitch.tv/streamername"
    cold_open: bool = False
    moment_type: str = ""
    title: str = ""
    language: str = "en"             # en | hinglish
    layout: str = "blur_fill"        # blur_fill | center_crop | facecam_split
    facecam: dict | None = None      # {x, y, w, h} as fractions of the source frame
    hook_text: str = ""              # on-screen hook
    hook_seconds: float = 0.0        # how long the hook stays on screen
    voice_path: str | None = None    # AI voiceover audio file for the hook line
    voice_seconds: float = 0.0
    punch_times: list[float] = field(default_factory=list)   # clip times of punch-ins
    source_offset: float = 0.0       # stream time where the `source` file starts (segments use stream time)
    # Meme edits (see edit/meme.py). Times are in the clip's timeline before the freeze.
    memes: bool = True               # quick fix can turn all of them off
    style: str | None = None         # caption style preset (None = the account set's default)
    focus_path: list = field(default_factory=list)   # [[clip time, centre 0..1]] for the "focus" layout
    sfx: list[dict] = field(default_factory=list)          # [{"t", "name", "gain"}]
    freeze_at: float | None = None   # the picture holds here...
    freeze_seconds: float = 0.0      # ...for this long
    ramp_start: float | None = None  # speed ramp into the payoff: this stretch plays faster
    ramp_end: float | None = None
    ramp_speed: float = 1.0
    shake_times: list[float] = field(default_factory=list)  # clip times (a shake on the freeze waits for it to end)
    emoji: dict | None = None        # {"name", "t", "seconds", "side"}

    @property
    def duration(self) -> float:
        """Length of the rendered video (the freeze frame adds time, a speed ramp saves some)."""
        total = sum(seg.duration for seg in self.segments)
        if self.ramp_start is not None and self.ramp_end is not None and self.ramp_speed > 1:
            total -= (self.ramp_end - self.ramp_start) * (1 - 1 / self.ramp_speed)
        return total + (self.freeze_seconds if self.freeze_at is not None else 0.0)
