"""Offline end-to-end test: sample video + fake chat log + fake transcript
go in, a finished 9:16 clip comes out. No stream, no API key, no Whisper."""
import sqlite3

from clipstudio.core import ffmpeg
from clipstudio.pipeline import process_video
from tests.sample import BURST_START, make_sample


def test_sample_video_becomes_a_reviewable_clip(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    clips = process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                          channel="teststreamer", platform="twitch", log=lambda *_: None)

    assert len(clips) == 1                                   # one moment in the sample, one clip
    clip = clips[0]
    assert clip["status"] == "review" and clip["qa"]["passed"]

    info = ffmpeg.probe(clip["path"])
    assert (info["width"], info["height"]) == (1080, 1920)
    assert info["has_audio"]
    assert cfg.get("story.min_seconds") - 1 <= info["duration"] <= cfg.get("story.max_seconds") + 2
    assert abs(info["duration"] - clip["duration"]) < 0.5    # render matches the plan

    # Added value on every clip: hook, voice, punch-in, and the originality checklist passes.
    assert clip["hook"] and len(clip["hooks"]) == 3
    assert clip["voice"] and clip["punch_times"]
    assert clip["qa"]["originality"]["passed"], clip["qa"]["originality"]

    # The database remembers the moment and the clip.
    conn = sqlite3.connect(cfg.path("paths.database", ""))
    conn.row_factory = sqlite3.Row
    moment = conn.execute("SELECT * FROM moments WHERE status = 'kept'").fetchone()
    assert moment is not None
    assert abs(moment["peak"] - (BURST_START + 2.5)) <= 5    # found the right moment
    assert conn.execute("SELECT COUNT(*) FROM clips WHERE status = 'review'").fetchone()[0] == 1
