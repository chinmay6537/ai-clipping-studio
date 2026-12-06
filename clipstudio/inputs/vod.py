"""VODs / past broadcasts, processed "audio first" to save disk and time:

  1. download ONLY the audio of the VOD (a 3-hour stream is ~200 MB)
  2. find moments from audio spikes (+ viewer clips with vod_offset on Twitch)
  3. cheap AI pass on those moments (transcribed from the audio)
  4. download ~45 s of 720p video for the shortlisted moments only
  5. same strong pass, editing and QA as everything else

Chat replay for VODs is not read yet (Phase 2), so VOD detection leans on
audio and viewer clips.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from ..core import db as dbmod
from ..core import ffmpeg
from ..core import twitch
from ..detect import viewer_clips
from ..pipeline import Context, Source, clip_candidates, find_all_candidates, store_candidates
from ..watch.recorder import tool
from .urls import ParsedURL


class VodError(RuntimeError):
    pass


def parse_clock(value: str | float | None) -> float | None:
    """'1:02:03' / '62:03' / '3723' -> seconds."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    seconds = 0.0
    for part in str(value).split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def _clock(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{int(seconds // 3600)}:{int(seconds % 3600 // 60):02d}:{seconds % 60:06.3f}"


class YtDlp:
    """Thin wrapper around the yt-dlp command line tool."""

    def __init__(self):
        self.cmd = tool("yt-dlp")

    def _run(self, args: list[str]) -> str:
        proc = subprocess.run([self.cmd, "--no-warnings", "--no-progress", *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            raise VodError(f"yt-dlp failed: {proc.stderr.strip()[-400:]}")
        return proc.stdout

    def probe(self, url: str) -> dict:
        info = json.loads(self._run(["-J", "--skip-download", url]))
        return {"id": str(info.get("id", "")), "is_live": bool(info.get("is_live")),
                "duration": float(info.get("duration") or 0),
                "channel": str(info.get("uploader_id") or info.get("channel") or info.get("uploader") or "").lower(),
                "title": info.get("title", ""), "extractor": str(info.get("extractor_key", "")).lower()}

    def audio(self, url: str, out_dir: Path, start: float | None, end: float | None) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        args = ["-f", "bestaudio/worst", "-o", str(out_dir / "audio.%(ext)s")]
        if start is not None or end is not None:
            args += ["--download-sections", f"*{_clock(start or 0)}-{_clock(end) if end else 'inf'}"]
        self._run(args + [url])
        found = sorted(out_dir.glob("audio.*"))
        if not found:
            raise VodError("yt-dlp finished but no audio file was written")
        return found[0]

    def section(self, url: str, start: float, end: float, out_path: Path, height: int) -> Path:
        """Downloads [start, end] at <= `height`p. Cuts are made frame-accurate
        (--force-keyframes-at-cuts), so the file really starts at `start`."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        self._run(["-f", f"bv*[height<={height}]+ba/b[height<={height}]/b",
                   "--download-sections", f"*{_clock(start)}-{_clock(end)}", "--force-keyframes-at-cuts",
                   "--merge-output-format", "mp4", "-o", str(out_path), url])
        if not out_path.exists():
            raise VodError("yt-dlp finished but the video section is missing")
        return out_path


def process_vod(ctx: Context, parsed: ParsedURL, language: str = "en", start: float | None = None,
                end: float | None = None, downloader=None, helix=None, channel: str = "",
                finder: str | None = None, max_clips: int | None = None, progress=None) -> list[dict]:
    """Runs the audio-first VOD flow. Returns one dict per finished clip."""
    cfg, log = ctx.cfg, ctx.log
    dl = downloader or YtDlp()
    info = dl.probe(parsed.url)
    if info["is_live"]:
        raise VodError("this link is a live stream - use `watch` / `add` instead")
    channel = channel or parsed.channel or info["channel"]
    vod_id = parsed.video_id or info["id"]
    folder = cfg.path("paths.vods", "data/vods") / re.sub(r"[^\w-]", "_", f"{parsed.platform}_{vod_id}")
    range_start = start or 0.0

    log(f"vod: downloading audio of '{info['title'][:60]}' ({info['duration'] / 60:.0f} min)")
    (progress or (lambda *a: None))("downloading", 3, "downloading the audio")
    audio = dl.audio(parsed.url, folder, start, end)
    duration = ffmpeg.probe(str(audio))["duration"]

    report = progress or (lambda *a: None)
    bucket = float(cfg.get("detect.bucket_seconds", 5))
    heat = None
    if parsed.platform == "twitch" and vod_id.isdigit() and (helix or twitch.has_credentials()):
        try:
            times = viewer_clips.vod_clip_times(helix or twitch.Helix(), vod_id)
            heat = viewer_clips.heat_series([t - range_start for t in times], bucket, int(duration // bucket) + 1)
            log(f"vod: {len(times)} viewer clip(s) found for this VOD")
        except twitch.TwitchError as e:
            log(f"vod: viewer clips unavailable ({e})")
    finder = finder or cfg.get("vod.moment_finder", "auto")
    max_clips = int(max_clips or cfg.get("vod.max_clips", cfg.get("detect.shortlist_size", 3)))
    candidates, words = find_all_candidates(ctx, str(audio), duration, [], finder, max_clips, ctx.profile,
                                            offset=range_start, heat=heat, progress=progress)
    candidates = sorted(candidates, key=lambda c: (c.cheap_score or 0, c.score), reverse=True)[
        :int(cfg.get("vod.max_candidates", 12))]
    for cand in candidates:
        cand.video, cand.offset = str(audio), range_start
    log(f"vod: {len(candidates)} candidate moment(s)")

    stream_id = dbmod.insert(ctx.conn, "streams", platform=parsed.platform, channel=channel or vod_id,
                             url=parsed.url, language=language)
    src = Source(stream_id, channel, parsed.platform, language)
    store_candidates(ctx, src, candidates)

    before = float(cfg.get("vod.window_before_seconds", 6))
    after = float(cfg.get("vod.window_after_seconds", 4))
    height = int(cfg.get("vod.video_height", 720))

    def fetch(cand):
        a, b = max(0.0, cand.start - before), cand.end + after
        path = dl.section(parsed.url, a, b, folder / f"window_{int(a)}.mp4", height)
        cand.video, cand.offset = str(path), a

    report("selecting", 55, f"choosing from {len(candidates)} candidate moments")
    return clip_candidates(ctx, src, candidates, [], default_video=str(audio), fetch_video=fetch,
                           words_cache=words, max_clips=max_clips, progress=progress)
