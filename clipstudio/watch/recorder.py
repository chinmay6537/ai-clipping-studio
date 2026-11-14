"""Rolling stream recorder.

    streamlink (or any command that writes MPEG-TS to stdout)
        | ffmpeg segment muxer -> seg_00000.ts, seg_00001.ts, ... + buf.csv

ffmpeg copies the stream without re-encoding (almost no CPU) and writes
each finished segment's start/end time into buf.csv. Every restart starts a
new "session" folder, so a dropped connection never corrupts the timeline.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


def tool(name: str) -> str:
    """Prefers the copy installed in this virtual environment."""
    local = Path(sys.executable).parent / name
    return str(local) if local.exists() else (shutil.which(name) or name)


def streamlink_cmd(url: str, quality: str, platform: str) -> list[str]:
    cmd = [tool("streamlink"), "--stdout", "--retry-open", "2", "--stream-segment-threads", "2"]
    if platform == "twitch":
        cmd.append("--twitch-disable-ads")
    return cmd + [url, quality]


@dataclass
class RecordedSegment:
    path: Path
    session: int
    wall_start: float
    wall_end: float


class Recorder:
    def __init__(self, name: str, source_cmd: list[str], out_dir: Path, segment_seconds: int = 10):
        self.name = name
        self.source_cmd = source_cmd
        self.out_dir = Path(out_dir)
        self.segment_seconds = segment_seconds
        self.session = -1
        self.src: subprocess.Popen | None = None
        self.seg: subprocess.Popen | None = None
        self._rows_read = 0
        self._session_wall0: float | None = None

    @property
    def session_dir(self) -> Path:
        return self.out_dir / f"s{self.session:03d}"

    def start(self) -> None:
        self.stop()
        self.session += 1
        self._rows_read, self._session_wall0 = 0, None
        self.session_dir.mkdir(parents=True, exist_ok=True)
        log = open(self.session_dir / "recorder.log", "ab")
        self.src = subprocess.Popen(self.source_cmd, stdout=subprocess.PIPE, stderr=log)
        self.seg = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "-",
             "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
             "-f", "segment", "-segment_time", str(self.segment_seconds),
             "-segment_list", str(self.session_dir / "buf.csv"), "-segment_list_type", "csv",
             str(self.session_dir / "seg_%05d.ts")],
            stdin=self.src.stdout, stdout=subprocess.DEVNULL, stderr=log)
        self.src.stdout.close()                     # if ffmpeg dies, the source gets a broken pipe and exits
        log.close()

    def alive(self) -> bool:
        return (self.src is not None and self.seg is not None
                and self.src.poll() is None and self.seg.poll() is None)

    def stop(self) -> None:
        for proc in (self.src, self.seg):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        self.src = self.seg = None

    def last_error(self) -> str:
        log = self.session_dir / "recorder.log"
        if self.session < 0 or not log.exists():
            return ""
        lines = [line for line in log.read_text("utf-8", "replace").splitlines() if line.strip()]
        return lines[-1][:200] if lines else ""

    def new_segments(self) -> list[RecordedSegment]:
        """Segments finished since the last call, with wall-clock times.

        The csv gives times relative to the session start. The first finished
        segment's file modification time anchors the session to the wall clock
        (it was written the moment its last frame arrived)."""
        csv = self.session_dir / "buf.csv"
        if self.session < 0 or not csv.exists():
            return []
        rows = [line.split(",") for line in csv.read_text().splitlines() if line.count(",") == 2]
        out = []
        for name, start, end in rows[self._rows_read:]:
            path = self.session_dir / name
            if not path.exists():
                continue
            if self._session_wall0 is None:
                self._session_wall0 = path.stat().st_mtime - float(end)
            out.append(RecordedSegment(path, self.session, self._session_wall0 + float(start),
                                       self._session_wall0 + float(end)))
        self._rows_read = len(rows)
        return out
