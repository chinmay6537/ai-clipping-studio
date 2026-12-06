"""'Create clips' jobs: upload a video or paste a link, get captioned clips.

A job is one video to clip: an uploaded file, a YouTube video, a Twitch /
Kick VOD. It runs in the background (one at a time) and reports progress:
downloading -> transcribing -> finding moments -> selecting -> editing.
A link to a LIVE stream is handed to the live watcher instead, which clips it
as moments happen.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from .core import db as dbmod
from .core.config import Config
from .inputs.urls import parse_url

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def create_job(conn, kind: str, source: str, title: str, language: str, finder: str, max_clips: int,
               start: float | None = None, end: float | None = None) -> int:
    return dbmod.insert(conn, "jobs", kind=kind, source=source, title=title[:200], language=language, finder=finder,
                        max_clips=max_clips, start=start, end=end, status="queued", stage="queued", progress=0,
                        message="waiting to start")


class JobRunner(threading.Thread):
    """Processes queued jobs one after another (video work is CPU-heavy)."""

    def __init__(self, cfg: Config, log=print, poll_seconds: float = 2.0):
        super().__init__(daemon=True, name="job-runner")
        self.cfg, self.log, self.poll = cfg, log, poll_seconds
        self._stop = threading.Event()
        self.wake = threading.Event()

    def stop(self) -> None:
        self._stop.set()
        self.wake.set()

    def run(self) -> None:
        conn = dbmod.connect(self.cfg.path("paths.database", "data/studio.db"))
        # Jobs interrupted by a restart start over.
        conn.execute("UPDATE jobs SET status = 'queued', stage = 'queued', progress = 0 WHERE status = 'running'")
        conn.commit()
        while not self._stop.is_set():
            row = conn.execute("SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                self.wake.wait(self.poll)
                self.wake.clear()
                continue
            self.run_job(conn, row)

    def run_job(self, conn, row) -> None:
        job_id = row["id"]

        def progress(stage: str, pct: int, message: str = "") -> None:
            dbmod.update(conn, "jobs", job_id, stage=stage, progress=max(0, min(100, int(pct))), message=message[:200])

        dbmod.update(conn, "jobs", job_id, status="running", stage="starting", progress=1, message="starting")
        try:
            clips = self.process(row, progress)
            ids = [c["clip_id"] for c in clips]
            note = f"{len(ids)} clip(s) ready" if ids else "no clip-worthy moments found in this video"
            dbmod.update(conn, "jobs", job_id, status="done", stage="done", progress=100, message=note, clip_ids=ids)
            self.log(f"job {job_id}: {note}")
        except Exception as e:                       # any failure ends the job, never the runner
            dbmod.update(conn, "jobs", job_id, status="failed", stage="failed", message=str(e)[:300])
            self.log(f"job {job_id} failed: {e}")

    def process(self, row, progress) -> list[dict]:
        from .inputs.vod import process_vod
        from .pipeline import Context, process_video

        if row["kind"] == "upload":
            return process_video(row["source"], self.cfg, channel=Path(row["title"]).stem[:40], platform="file",
                                 language=row["language"], log=self.log, finder=row["finder"],
                                 max_clips=row["max_clips"], progress=progress)
        parsed = parse_url(row["source"])
        ctx = Context.create(self.cfg, log=self.log)
        try:
            return process_vod(ctx, parsed, row["language"], row["start"], row["end"], finder=row["finder"],
                               max_clips=row["max_clips"], progress=progress)
        finally:
            ctx.conn.close()


def submit_link(conn, url: str, language: str, finder: str, max_clips: int, start: float | None,
                end: float | None) -> dict:
    """A link becomes a clipping job, or - if it is a live stream - a watched stream."""
    parsed = parse_url(url)
    if parsed.kind == "live":
        dbmod.insert(conn, "inputs", url=parsed.url, platform=parsed.platform, kind="live", channel=parsed.channel,
                     language=language)
        job = create_job(conn, "live", parsed.url, parsed.channel or parsed.url, language, finder, max_clips)
        dbmod.update(conn, "jobs", job, status="watching", stage="watching", progress=0,
                     message="live stream: clips appear in Review as moments happen (the watcher must be running)")
        return {"job": job, "live": True}
    title = f"{parsed.platform} {parsed.video_id or parsed.channel or ''}".strip()
    return {"job": create_job(conn, "link", parsed.url, title, language, finder, max_clips, start, end), "live": False}


def job_json(conn, row) -> dict:
    ids = dbmod.loads(row["clip_ids"], []) or []
    clips = []
    for clip_id in ids:
        c = conn.execute("SELECT id, status, duration, hook, version FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if c:
            clips.append({"id": c["id"], "status": c["status"], "duration": round(c["duration"] or 0, 1),
                          "hook": c["hook"], "version": c["version"] or 1})
    return {"id": row["id"], "kind": row["kind"], "title": row["title"], "status": row["status"],
            "stage": row["stage"], "progress": row["progress"] or 0, "message": row["message"],
            "language": row["language"], "max_clips": row["max_clips"], "clips": clips,
            "created_at": row["created_at"], "age": round(time.time() - (row["created_at"] or time.time()))}
