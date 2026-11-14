"""Runs the live side: many streams at once, plus pasted links and VODs.

Main thread (every second):
  - picks up links added with `python -m clipstudio add ...` (the `inputs` table)
  - ticks every stream watcher (records, reads chat, detects moments)
  - runs discovery every few minutes when Twitch keys are set
  - writes data/health.json for the dashboard

Worker thread: turns each detected moment (and each VOD) into clips, so
slow AI calls and renders never block recording or detection.
"""
from __future__ import annotations

import json
import queue
import shutil
import threading
import time
from pathlib import Path

from ..core import db as dbmod
from ..core import twitch
from ..core.config import Config, load_profile
from ..inputs.discovery import LiveStream, clip_language, discover_twitch
from ..inputs.urls import ParsedURL, parse_url
from ..pipeline import Context, Source, clip_candidates, store_candidates
from .chat_twitch import TwitchChat
from .recorder import Recorder, streamlink_cmd
from .stream import ClipJob, StreamWatcher


class Worker(threading.Thread):
    """Consumes clip jobs and VOD jobs one at a time."""

    def __init__(self, cfg: Config, jobs: queue.Queue, log=print):
        super().__init__(daemon=True, name="clip-worker")
        self.cfg, self.jobs, self.log = cfg, jobs, log
        self.stream_ids: dict[str, int] = {}
        self.busy = ""

    def run(self) -> None:
        ctx = Context.create(self.cfg, log=self.log)      # this thread's own DB connection
        while True:
            job = self.jobs.get()
            if job is None:
                break
            try:
                if isinstance(job, ClipJob):
                    self.busy = f"clipping {job.key}"
                    self._clip(ctx, job)
                else:
                    self.busy = f"vod {job['url']}"
                    self._vod(ctx, job)
            except Exception as e:                        # one bad job must never stop the studio
                self.log(f"worker: job failed: {e}")
            finally:
                self.busy = ""

    def _clip(self, ctx: Context, job: ClipJob) -> list[dict]:
        if job.key not in self.stream_ids:
            self.stream_ids[job.key] = dbmod.insert(ctx.conn, "streams", platform=job.platform, channel=job.channel,
                                                    language=job.language)
        src = Source(self.stream_ids[job.key], job.channel, job.platform, job.language)
        store_candidates(ctx, src, [job.candidate])
        self.log(f"{job.key}: moment at {job.candidate.peak:.0f}s (score {job.candidate.score:.1f}) -> AI selection")
        return clip_candidates(ctx, src, [job.candidate], job.chat, default_video=job.candidate.video)

    def _vod(self, ctx: Context, job: dict) -> None:
        from ..inputs.vod import VodError, YtDlp, process_vod

        parsed = parse_url(job["url"])
        try:
            if parsed.kind == "unknown":
                info = YtDlp().probe(parsed.url)
                if info["is_live"]:                       # turned out to be live: hand back to the watcher
                    dbmod.update(ctx.conn, "inputs", job["id"], kind="live", status="new",
                                 channel=parsed.channel or info["channel"])
                    return
            clips = process_vod(ctx, parsed, job.get("language") or "en", job.get("start"), job.get("end"))
            dbmod.update(ctx.conn, "inputs", job["id"], status="done", note=f"{len(clips)} clip(s)")
        except VodError as e:
            dbmod.update(ctx.conn, "inputs", job["id"], status="failed", note=str(e)[:300])
            self.log(f"vod failed: {e}")


class LiveManager:
    def __init__(self, cfg: Config, discovery: bool | None = None, log=print,
                 recorder_factory=None, chat_factory=None, helix=None):
        self.cfg, self.log = cfg, log
        self.profile = load_profile(cfg)
        self.conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        self.watchers: dict[str, StreamWatcher] = {}
        self.jobs: queue.Queue = queue.Queue()
        self.worker = Worker(cfg, self.jobs, log)
        self.recorder_factory = recorder_factory or self._default_recorder
        self.chat_factory = chat_factory or self._default_chat
        self.helix = helix
        if self.helix is None and twitch.has_credentials():
            self.helix = twitch.Helix()
        want = cfg.get("watch.discovery", True) if discovery is None else discovery
        self.discovery = bool(want and self.helix is not None)
        self._next_tick: dict[str, float] = {}
        self._next_discovery = 0.0
        self._next_cleanup = 0.0
        self._next_publish = 0.0
        self._next_stats = time.time() + 300           # first stats refresh 5 minutes after start
        self._ended: dict[str, float] = {}               # key -> when it ended (avoid instant re-adding)
        self._stop = threading.Event()

    # ---- factories (tests swap these out) -----------------------------------
    def _default_recorder(self, key: str, parsed: ParsedURL) -> Recorder:
        out = self.cfg.path("paths.buffers", "data/buffers") / key.replace(":", "_")
        cmd = streamlink_cmd(parsed.url, self.cfg.get("watch.quality", "720p,best"), parsed.platform)
        return Recorder(key, cmd, out, int(self.cfg.get("watch.segment_seconds", 10)))

    def _default_chat(self, parsed: ParsedURL):
        # Kick and YouTube chat arrive in Phase 2; those streams use audio (+ clips) only.
        return TwitchChat(parsed.channel) if parsed.platform == "twitch" else None

    def _clip_signal(self, parsed: ParsedURL, wall0: float):
        if parsed.platform != "twitch" or self.helix is None:
            return None
        helix = self.helix
        try:
            broadcaster = helix.user_id(parsed.channel)
        except twitch.TwitchError:
            return None
        if not broadcaster:
            return None
        from ..detect.viewer_clips import live_clip_times
        return lambda since, now: live_clip_times(helix, broadcaster, since, now, wall0)

    # ---- adding / removing streams --------------------------------------------
    def disk_ok(self) -> bool:
        folder = self.cfg.path("paths.buffers", "data/buffers")
        folder.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(folder).free / 1e9 >= float(self.cfg.get("watch.min_free_gb", 3))

    def add_live(self, parsed: ParsedURL, language: str, origin: str = "manual") -> str:
        """Starts watching a stream. Returns a short status message."""
        key = f"{parsed.platform}:{parsed.channel}"
        blocklist = {c.lower() for c in self.cfg.get("watch.blocklist", []) or []}
        if parsed.channel in blocklist:
            return f"{key} is on the blocklist"
        if key in self.watchers and self.watchers[key].status not in ("ended", "stopped"):
            return f"{key} is already being watched"
        if not self.disk_ok():
            return f"not enough free disk space to record {key}"
        active = [w for w in self.watchers.values() if w.status not in ("ended", "stopped")]
        if len(active) >= int(self.cfg.get("watch.max_streams", 3)):
            if origin != "manual":
                return "all stream slots are busy"
            discovered = [w for w in active if w.origin == "discovered"]
            if not discovered:
                return "all stream slots are busy with streams you added - raise watch.max_streams"
            self.remove(discovered[-1].key, "made room for a pasted link")
        wall0 = time.time()
        watcher = StreamWatcher(self.cfg, self.profile, key, parsed.platform, parsed.channel, language,
                                self.recorder_factory(key, parsed), self.chat_factory(parsed),
                                self._clip_signal(parsed, wall0), origin, wall0)
        watcher.start()
        self.watchers[key] = watcher
        self._next_tick[key] = wall0 + float(self.cfg.get("watch.analyze_every_seconds", 10))
        return f"watching {key} ({language})"

    def remove(self, key: str, reason: str = "") -> None:
        watcher = self.watchers.pop(key, None)
        if watcher is not None:
            watcher.stop()
            self.log(f"stopped {key}{': ' + reason if reason else ''}")

    # ---- the loop ---------------------------------------------------------------
    def poll_inputs(self) -> None:
        for row in self.conn.execute("SELECT * FROM inputs WHERE status = 'new' ORDER BY id").fetchall():
            parsed = parse_url(row["url"])
            kind = row["kind"] or parsed.kind
            if kind == "live" and (parsed.channel or row["channel"]):
                parsed.channel = parsed.channel or row["channel"]
                message = self.add_live(parsed, row["language"] or "en", "manual")
                ok = message.startswith("watching") or "already" in message
                dbmod.update(self.conn, "inputs", row["id"], status="watching" if ok else "failed", note=message)
                self.log(message)
            else:
                dbmod.update(self.conn, "inputs", row["id"], status="processing", note="queued for the worker")
                self.jobs.put(dict(row))
                self.log(f"queued {row['url']} for VOD processing")

    def discover(self, now: float) -> None:
        if not self.discovery or now < self._next_discovery:
            return
        self._next_discovery = now + float(self.cfg.get("watch.discover_every_minutes", 10)) * 60
        try:
            streams: list[LiveStream] = discover_twitch(self.cfg, self.profile, self.helix)
        except Exception as e:
            self.log(f"discovery failed: {e}")
            return
        for s in streams:
            key = f"twitch:{s.channel.lower()}"
            if key in self.watchers or now - self._ended.get(key, 0) < 1800:
                continue
            parsed = ParsedURL(f"https://www.twitch.tv/{s.channel}", "twitch", "live", s.channel.lower())
            message = self.add_live(parsed, clip_language(self.cfg, s.language),
                                    "watchlist" if s.priority >= 1e9 else "discovered")
            if not message.startswith("watching"):
                break                                     # slots or disk full
            self.log(f"discovery: {message} - {s.viewers} viewers")

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.poll_inputs()
        self.discover(now)
        every = float(self.cfg.get("watch.analyze_every_seconds", 10))
        for key, watcher in list(self.watchers.items()):
            if now < self._next_tick.get(key, 0):
                continue
            self._next_tick[key] = now + every
            for job in watcher.tick(now):
                self.log(f"{key}: moment detected at {job.candidate.peak:.0f}s, score {job.candidate.score:.1f}")
                self.jobs.put(job)
            if watcher.status == "ended":
                self._ended[key] = now
                self.remove(key, "stream ended or link unavailable")
        self.maintain(now)
        self.publish(now)
        self.write_health()

    def publish(self, now: float) -> None:
        """Automatic uploads for platforms whose API route is switched on."""
        if now < self._next_publish:
            return
        self._next_publish = now + 60
        from ..publish import youtube
        if youtube.enabled(self.cfg):
            youtube.publish_pending(self.cfg, self.conn, log=self.log)
        # Stats for YouTube posts, every few hours, if a channel is connected.
        if now >= self._next_stats:
            self._next_stats = now + float(self.cfg.get("analytics.youtube_refresh_hours", 6)) * 3600
            if any(youtube.token_path(self.cfg, lang).exists() for lang in ("en", "hinglish")):
                from ..analytics.youtube_stats import update_youtube_stats
                count = update_youtube_stats(self.cfg, self.conn, log=self.log)
                if count:
                    self.log(f"youtube stats: updated {count} post(s)")

    def maintain(self, now: float) -> None:
        """Periodic disk cleanup, so a long launch week never fills the disk."""
        if now < self._next_cleanup:
            return
        self._next_cleanup = now + float(self.cfg.get("storage.cleanup_every_minutes", 30)) * 60
        from ..maintenance import cleanup
        try:
            report = cleanup(self.cfg, self.conn)
        except OSError as e:
            self.log(f"cleanup failed: {e}")
            return
        if report["files"] or report["folders"]:
            self.log(f"cleanup: freed {report['freed_mb']} MB ({report['files']} files, {report['folders']} folders)")

    def write_health(self) -> None:
        path = self.cfg.path("paths.health", "data/health.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        from ..maintenance import disk_free_gb
        data = {"updated": time.time(), "worker": self.worker.busy, "queued_jobs": self.jobs.qsize(),
                "discovery": self.discovery, "disk_ok": self.disk_ok(), "disk_free_gb": disk_free_gb(self.cfg),
                "streams": [w.health() for w in self.watchers.values()]}
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)

    def run(self) -> None:
        self.worker.start()
        if not self.discovery:
            self.log("discovery off (no Twitch keys or disabled) - watching pasted links only")
        try:
            while not self._stop.is_set():
                self.tick()
                self._stop.wait(1.0)
        except KeyboardInterrupt:
            self.log("stopping...")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self._stop.set()
        for key in list(self.watchers):
            self.remove(key, "shutting down")
        self.jobs.put(None)
