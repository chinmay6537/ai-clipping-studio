"""One watched stream: rolling buffer + chat + viewer clips -> live moments.

Timeline: everything uses "stream time" = seconds since this watcher was
created (wall clock). Segments, chat messages and viewer clips are all put
on that one axis, so they line up even across recorder restarts.

Every `tick()`:
  1. pick up newly finished segments and measure their loudness
  2. restart the recorder if it died (or mark the stream ended)
  3. delete segments older than the buffer
  4. score the recent past; for each NEW moment whose reaction is already
     recorded, cut a short window file and return it as a job
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..core import ffmpeg
from ..core.config import Config
from ..core.models import Candidate, ChatMessage
from ..detect import audio_spike, scorer, viewer_clips
from ..pipeline import signal_series


@dataclass
class Segment:
    path: Path
    session: int
    start: float          # stream time
    end: float


@dataclass
class ClipJob:
    """A detected live moment, ready for AI selection and editing."""
    key: str
    platform: str
    channel: str
    language: str
    candidate: Candidate
    chat: list[ChatMessage] = field(default_factory=list)
    profile: dict | None = None        # the stream's game profile at the time of the moment


def power_mean_db(values: list[float]) -> float:
    return 10 * math.log10(sum(10 ** (v / 10) for v in values) / len(values))


def extract_window(segments: list[Segment], start: float, end: float, out_path: Path) -> tuple[Path, float] | None:
    """Joins the buffered segments covering [start, end] into one mp4 (no
    re-encoding). Returns (path, stream time where the file starts), or None
    if the footage is not (or no longer) in the buffer."""
    covering = [s for s in segments if s.end > start and s.start < end]
    if not covering:
        return None
    # Stay inside one recorder session and stop at any gap in the recording.
    run = [covering[0]]
    for seg in covering[1:]:
        if seg.session != run[-1].session or seg.start - run[-1].end > 1.5:
            break
        run.append(seg)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg.run(["-i", "concat:" + "|".join(str(s.path) for s in run), "-map", "0:v:0?", "-map", "0:a:0?",
                "-c", "copy", "-movflags", "+faststart", str(out_path)])
    return out_path, run[0].start


class StreamWatcher:
    def __init__(self, cfg: Config, profile: dict, key: str, platform: str, channel: str, language: str,
                 recorder, chat=None, clip_signal=None, origin: str = "manual", wall0: float | None = None):
        self.cfg, self.profile = cfg, profile
        self.key, self.platform, self.channel, self.language = key, platform, channel, language
        self.recorder = recorder          # .start() .stop() .alive() .new_segments() .last_error()
        self.chat_reader = chat           # .drain() -> [(wall, user, text)] .stop() (or None)
        self.clip_signal = clip_signal    # callable(since_wall, now_wall) -> [stream times] (or None)
        self.origin = origin              # manual | discovered | watchlist
        self.wall0 = wall0 if wall0 is not None else time.time()
        self.windows_dir = cfg.path("paths.windows", "data/windows")

        self.segments: list[Segment] = []
        self.loudness: dict[int, float] = {}          # stream second -> dB
        self.chat: list[ChatMessage] = []
        self.clip_times: list[float] = []
        self.emitted: list[float] = []                # peaks already turned into jobs
        self.restarts = 0
        self.next_restart = 0.0
        self.status = "starting"
        self.moments = 0
        self._last_clip_poll = self.wall0
        self._last_healthy = self.wall0

    # ---- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        self.recorder.start()
        if self.chat_reader is not None:
            self.chat_reader.start()
        self.status = "recording"

    def stop(self) -> None:
        self.recorder.stop()
        if self.chat_reader is not None:
            self.chat_reader.stop()
        if self.status != "ended":
            self.status = "stopped"
        # The rolling buffer is useless once we stop (a restart starts a new
        # timeline), so free the disk. Moment windows are kept for review.
        for seg in self.segments:
            seg.path.unlink(missing_ok=True)
        self.segments = []

    # ---- the loop ---------------------------------------------------------------
    def tick(self, now: float | None = None) -> list[ClipJob]:
        now = time.time() if now is None else now
        self._ingest(now)
        self._supervise(now)
        self._trim(now)
        return self._detect()

    def _ingest(self, now: float) -> None:
        for rec in self.recorder.new_segments():
            seg = Segment(rec.path, rec.session, rec.wall_start - self.wall0, rec.wall_end - self.wall0)
            self.segments.append(seg)
            self._last_healthy = now
            try:
                for k, db in enumerate(audio_spike.loudness_series(str(seg.path), 1.0)):
                    self.loudness[int(seg.start) + k] = db
            except ffmpeg.FFmpegError:
                pass                                  # silent / video-only segment: no loudness
        if self.chat_reader is not None:
            self.chat += [ChatMessage(wall - self.wall0, user, text, self.platform)
                          for wall, user, text in self.chat_reader.drain()]
        if self.clip_signal is not None and now - self._last_clip_poll >= 60:
            try:
                self.clip_times += self.clip_signal(self._last_clip_poll - 60, now)
                self.clip_times = sorted(set(round(t, 1) for t in self.clip_times))
            except Exception:                        # network hiccup: try again next minute
                pass
            self._last_clip_poll = now

    def _supervise(self, now: float) -> None:
        if self.status in ("ended", "stopped") or self.recorder.alive():
            if now - self._last_healthy > 120:
                self.restarts = 0                     # healthy for a while: forgive old crashes
            return
        max_restarts = int(self.cfg.get("watch.max_restarts", 4))
        if self.restarts >= max_restarts:
            self.status = "ended"                     # offline, or the link is dead
            self.stop()
            return
        if now >= self.next_restart:
            self.restarts += 1
            self.next_restart = now + min(5 * 2 ** self.restarts, 120)
            self.status = "restarting"
            self.recorder.start()

    def _trim(self, now: float) -> None:
        buffer_s = float(self.cfg.get("watch.buffer_minutes", 10)) * 60
        latest = self.segments[-1].end if self.segments else 0.0
        keep = []
        for seg in self.segments:
            if seg.end < latest - buffer_s:
                seg.path.unlink(missing_ok=True)
            else:
                keep.append(seg)
        self.segments = keep
        horizon = self._analysis_origin()
        self.chat = [m for m in self.chat if m.t >= horizon]
        self.loudness = {s: v for s, v in self.loudness.items() if s >= horizon}
        self.clip_times = [t for t in self.clip_times if t >= horizon]
        self.emitted = [p for p in self.emitted if p >= horizon - 120]
        if self.recorder.alive():
            self.status = "recording"

    def _analysis_origin(self) -> float:
        """Scores need ~2 minutes of history before the buffer as a baseline."""
        if not self.segments:
            return 0.0
        bucket = float(self.cfg.get("detect.bucket_seconds", 5))
        baseline = float(self.cfg.get("detect.baseline_seconds", 120))
        return math.floor(max(0.0, self.segments[0].start - baseline) / bucket) * bucket

    def bucket_loudness(self, origin: float, end: float) -> list[float]:
        """Loudness per detection bucket between origin and end. Gaps are filled
        with the previous value so a recording gap never looks like a spike."""
        bucket = float(self.cfg.get("detect.bucket_seconds", 5))
        n = max(0, int(math.ceil((end - origin) / bucket)))
        out: list[float | None] = []
        for k in range(n):
            a = int(origin + k * bucket)
            values = [self.loudness[s] for s in range(a, int(a + bucket)) if s in self.loudness]
            out.append(power_mean_db(values) if values else None)
        known = next((v for v in out if v is not None), -60.0)
        filled = []
        for v in out:
            known = v if v is not None else known
            filled.append(known)
        return filled

    def _detect(self) -> list[ClipJob]:
        if len(self.segments) < 2 or self.status == "ended":
            return []
        latest = self.segments[-1].end
        buffer_start = self.segments[0].start
        origin = self._analysis_origin()
        bucket = float(self.cfg.get("detect.bucket_seconds", 5))
        duration = latest - origin
        chat_local = [ChatMessage(m.t - origin, m.user, m.text, m.platform) for m in self.chat if m.t < latest]
        heat = viewer_clips.heat_series([t - origin for t in self.clip_times], bucket,
                                        int(math.ceil(duration / bucket))) if self.clip_times else None
        scores, chat_z, audio_z, buckets = signal_series(self.cfg, self.profile, chat_local,
                                                         self.bucket_loudness(origin, latest), duration, heat)
        cooldown = float(self.cfg.get("detect.cooldown_seconds", 45))
        before = float(self.cfg.get("vod.window_before_seconds", 6))
        after = float(self.cfg.get("vod.window_after_seconds", 4))
        jobs = []
        for cand in scorer.find_candidates(scores, chat_z, audio_z, buckets, duration, self.cfg):
            cand.start, cand.end, cand.peak = cand.start + origin, cand.end + origin, cand.peak + origin
            cand.signals["bucket_t"] += origin
            if cand.end > latest - 0.5:                       # reaction not recorded yet: wait
                continue
            if cand.start < buffer_start or any(abs(cand.peak - p) < cooldown for p in self.emitted):
                continue
            self.emitted.append(cand.peak)
            out = self.windows_dir / f"{self.key.replace(':', '_')}_{int(self.wall0)}_{int(cand.peak)}.mp4"
            window = extract_window(self.segments, max(buffer_start, cand.start - before), cand.end + after, out)
            if window is None:
                continue
            cand.video, cand.offset = str(window[0]), window[1]
            cand.signals["viewer_clips"] = sum(1 for t in self.clip_times if abs(t - cand.peak) <= 20)
            self.moments += 1
            chat_near = [m for m in self.chat if cand.start - 30 <= m.t <= cand.end + 30]
            jobs.append(ClipJob(self.key, self.platform, self.channel, self.language, cand, chat_near, self.profile))
        return jobs

    def health(self) -> dict:
        latest = self.segments[-1].end if self.segments else 0.0
        recent_chat = sum(1 for m in self.chat if m.t >= latest - 60)
        return {"key": self.key, "platform": self.platform, "channel": self.channel, "language": self.language,
                "origin": self.origin, "status": self.status, "buffer_seconds": round(
                    latest - self.segments[0].start, 1) if self.segments else 0.0,
                "segments": len(self.segments), "chat_per_min": recent_chat,
                "chat_connected": getattr(self.chat_reader, "connected", None),
                "viewer_clips": len(self.clip_times), "moments": self.moments, "restarts": self.restarts,
                "last_error": self.recorder.last_error() if self.status != "recording" else ""}
