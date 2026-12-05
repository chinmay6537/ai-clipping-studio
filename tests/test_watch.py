"""Tests for the live side: recorder, stream watcher, manager - offline,
using the synthetic sample video split into stream segments."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from clipstudio.core import ffmpeg
from clipstudio.core.config import load_profile
from clipstudio.inputs.urls import parse_url
from clipstudio.pipeline import Context
from clipstudio.watch.manager import LiveManager, Worker
from clipstudio.watch.recorder import RecordedSegment, Recorder
from clipstudio.watch.stream import StreamWatcher
from tests.sample import BURST_START, make_sample


def segment_file(video: Path, out_dir: Path, seconds: int = 10) -> list[tuple[Path, float, float]]:
    """Splits a file into .ts segments exactly like the live recorder does."""
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-c", "copy",
                    "-f", "segment", "-segment_time", str(seconds), "-segment_list", str(out_dir / "buf.csv"),
                    "-segment_list_type", "csv", str(out_dir / "seg_%05d.ts")], check=True)
    rows = [line.split(",") for line in (out_dir / "buf.csv").read_text().splitlines()]
    return [(out_dir / name, float(a), float(b)) for name, a, b in rows]


class FakeRecorder:
    """Hands out pre-made segments as if they were being recorded live."""

    def __init__(self, segments, wall0):
        self.pending = [RecordedSegment(p, 0, wall0 + a, wall0 + b) for p, a, b in segments]
        self.is_alive, self.starts = True, 0

    def start(self):
        self.starts += 1

    def stop(self):
        self.is_alive = False

    def alive(self):
        return self.is_alive

    def last_error(self):
        return "fake error"

    def new_segments(self):
        out, self.pending = self.pending, []
        return out


class FakeChat:
    def __init__(self, messages=()):
        self.messages, self.connected = list(messages), True

    def start(self):
        pass

    def stop(self):
        pass

    def drain(self):
        out, self.messages = self.messages, []
        return out


@pytest.fixture
def sample(tmp_path):
    return make_sample(tmp_path / "sample")


def chat_rows(path):
    import json
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


def test_recorder_makes_segments_in_real_time(tmp_path):
    source = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re",
              "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4",
              "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-c:a", "aac", "-f", "mpegts", "-"]
    rec = Recorder("test", source, tmp_path / "buf", segment_seconds=1)
    rec.start()
    deadline = time.time() + 15
    while rec.alive() and time.time() < deadline:
        time.sleep(0.2)
    if rec.seg is not None:
        rec.seg.wait(timeout=10)                 # the source ended first; let ffmpeg finish the list
    segments = rec.new_segments()
    rec.stop()
    assert len(segments) >= 3
    for a, b in zip(segments, segments[1:]):
        assert abs(b.wall_start - a.wall_end) < 0.01            # contiguous timeline
    assert abs(segments[0].wall_start - rec_start_estimate(segments)) < 3
    assert rec.new_segments() == []                             # each segment reported once


def rec_start_estimate(segments):
    return segments[-1].wall_end - sum(s.wall_end - s.wall_start for s in segments)


def test_watcher_detects_the_moment_once_and_cuts_a_window(cfg, sample, tmp_path):
    cfg.data["paths"]["windows"] = str(tmp_path / "windows")
    wall0 = 1_000_000.0
    segs = segment_file(sample["video"], tmp_path / "segs")
    chat = FakeChat([(wall0 + r["t"], r["user"], r["text"]) for r in chat_rows(sample["chat"])])
    watcher = StreamWatcher(cfg, load_profile(cfg), "twitch:teststreamer", "twitch", "teststreamer", "en",
                            FakeRecorder(segs, wall0), chat, wall0=wall0)
    watcher.start()
    jobs = watcher.tick(wall0 + 101)
    assert len(jobs) == 1
    cand = jobs[0].candidate
    assert abs(cand.peak - (BURST_START + 2.5)) <= 5
    assert Path(cand.video).exists() and cand.offset <= cand.start - 5
    length = ffmpeg.probe(cand.video)["duration"]
    assert cand.offset + length >= cand.end                    # the window covers the whole moment
    assert jobs[0].chat                                        # chat around the moment travels with the job
    assert watcher.tick(wall0 + 111) == []                     # never the same moment twice
    health = watcher.health()
    assert health["moments"] == 1 and health["segments"] == len(segs)
    watcher.stop()
    assert not any(path.exists() for path, _, _ in segs)       # buffer freed on stop...
    assert Path(cand.video).exists()                           # ...but the moment window is kept


def test_worker_turns_a_live_job_into_a_reviewable_clip(cfg, sample, tmp_path):
    cfg.data["paths"]["windows"] = str(tmp_path / "windows")
    wall0 = 2_000_000.0
    segs = segment_file(sample["video"], tmp_path / "segs")
    chat = FakeChat([(wall0 + r["t"], r["user"], r["text"]) for r in chat_rows(sample["chat"])])
    watcher = StreamWatcher(cfg, load_profile(cfg), "twitch:teststreamer", "twitch", "teststreamer", "en",
                            FakeRecorder(segs, wall0), chat, wall0=wall0)
    watcher.start()
    job = watcher.tick(wall0 + 101)[0]

    # The sample's word file is in stream time already (the stream "started" with the video).
    worker = Worker(cfg, None, log=lambda *_: None)
    ctx = Context.create(cfg, words_file=sample["words"], log=lambda *_: None)
    clips = worker._clip(ctx, job)
    assert len(clips) == 1 and clips[0]["status"] == "review", clips
    info = ffmpeg.probe(clips[0]["path"])
    assert (info["width"], info["height"]) == (1080, 1920)


def test_old_segments_are_deleted_from_the_buffer(cfg, sample, tmp_path):
    cfg.data["watch"]["buffer_minutes"] = 0.5                  # keep 30 s
    wall0 = 3_000_000.0
    segs = segment_file(sample["video"], tmp_path / "segs")
    watcher = StreamWatcher(cfg, load_profile(cfg), "twitch:x", "twitch", "x", "en",
                            FakeRecorder(segs, wall0), FakeChat(), wall0=wall0)
    watcher.start()
    watcher.tick(wall0 + 101)
    assert watcher.segments[0].start >= 100 - 30 - 10
    assert not segs[0][0].exists() and segs[-1][0].exists()


def test_dead_recorder_is_restarted_then_marked_ended(cfg, tmp_path):
    cfg.data["watch"]["max_restarts"] = 2
    rec = FakeRecorder([], 0)
    watcher = StreamWatcher(cfg, load_profile(cfg), "twitch:x", "twitch", "x", "en", rec, None, wall0=0)
    watcher.start()
    rec.is_alive = False
    now = 10.0
    for _ in range(10):
        watcher.tick(now)
        now += 200
    assert rec.starts == 3                                      # first start + 2 restarts
    assert watcher.status == "ended"


def test_manager_picks_up_pasted_links_and_respects_limits(cfg, tmp_path):
    from clipstudio.core import db as dbmod

    cfg.data["watch"].update({"max_streams": 1, "blocklist": ["nope"]})
    made = []
    manager = LiveManager(cfg, discovery=False, log=lambda *_: None,
                          recorder_factory=lambda key, parsed: made.append(key) or FakeRecorder([], 0),
                          chat_factory=lambda parsed: None, helix=None)
    conn = manager.conn
    dbmod.insert(conn, "inputs", url="https://twitch.tv/first", platform="twitch", kind="live",
                 channel="first", language="hinglish")
    dbmod.insert(conn, "inputs", url="https://www.twitch.tv/videos/123", platform="twitch", kind="vod", language="en")
    manager.tick()
    assert list(manager.watchers) == ["twitch:first"]
    assert manager.watchers["twitch:first"].language == "hinglish"
    assert manager.jobs.qsize() == 1                            # the VOD went to the worker queue
    statuses = dict(conn.execute("SELECT url, status FROM inputs").fetchall())
    assert statuses == {"https://twitch.tv/first": "watching", "https://www.twitch.tv/videos/123": "processing"}

    assert "blocklist" in manager.add_live(parse_url("twitch.tv/nope"), "en")
    # Slots full: a discovered stream gives way to a pasted link, but not the other way round.
    manager.watchers["twitch:first"].origin = "discovered"
    assert manager.add_live(parse_url("twitch.tv/second"), "en", "discovered") == "all stream slots are busy"
    assert manager.add_live(parse_url("twitch.tv/second"), "en", "manual").startswith("watching")
    assert list(manager.watchers) == ["twitch:second"]
    manager.write_health()
    assert "twitch:second" in Path(cfg.path("paths.health", "")).read_text()
    manager.shutdown()


def test_each_watched_stream_uses_its_games_profile(cfg, tmp_path):
    manager = LiveManager(cfg, discovery=False, log=lambda *_: None,
                          recorder_factory=lambda key, parsed: FakeRecorder([], 0),
                          chat_factory=lambda parsed: None, helix=None)
    manager.add_live(parse_url("twitch.tv/builder"), "en", "discovered", game="Minecraft")
    manager.add_live(parse_url("twitch.tv/gtaguy"), "en", "discovered", game="Grand Theft Auto V")
    manager.add_live(parse_url("twitch.tv/talker"), "en", "manual")                # unknown game (no Twitch keys)
    assert manager.watchers["twitch:builder"].profile["name"] == "Minecraft"
    assert manager.watchers["twitch:gtaguy"].profile["profile_file"] == "gta5"
    assert manager.watchers["twitch:talker"].profile["profile_file"] == "general"
    manager.shutdown()

    cfg.data["profile"] = "valorant"                                                # --profile valorant wins
    pinned = LiveManager(cfg, discovery=False, log=lambda *_: None,
                         recorder_factory=lambda key, parsed: FakeRecorder([], 0),
                         chat_factory=lambda parsed: None, helix=None)
    pinned.add_live(parse_url("twitch.tv/builder"), "en", "discovered", game="Minecraft")
    assert pinned.watchers["twitch:builder"].profile["profile_file"] == "valorant"
    pinned.shutdown()
