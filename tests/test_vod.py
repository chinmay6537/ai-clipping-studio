"""VOD flow test with a fake downloader (no internet): audio first, then
video only for the shortlisted moment."""
import subprocess

from clipstudio.core import ffmpeg
from clipstudio.inputs.urls import parse_url
from clipstudio.inputs.vod import process_vod
from clipstudio.pipeline import Context
from tests.sample import BURST_START, make_sample


class FakeDownloader:
    """Pretends the sample video is a Twitch VOD."""

    def __init__(self, video):
        self.video = video
        self.sections = []

    def probe(self, url):
        return {"id": "123", "is_live": False, "duration": 100.0, "channel": "teststreamer",
                "title": "test vod", "extractor": "twitchvod"}

    def audio(self, url, out_dir, start, end):
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "audio.m4a"
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        if start is not None:
            args += ["-ss", str(start)]
        if end is not None:
            args += ["-to", str(end)]
        subprocess.run(args + ["-i", str(self.video), "-vn", "-c:a", "copy", str(out)], check=True)
        return out

    def section(self, url, start, end, out_path, height):
        self.sections.append((start, end))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(start), "-to", str(end),
                        "-i", str(self.video), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                        str(out_path)], check=True)
        return out_path


def test_vod_audio_first_flow(cfg, tmp_path):
    cfg.data["paths"]["vods"] = str(tmp_path / "vods")
    sample = make_sample(tmp_path / "sample")
    dl = FakeDownloader(sample["video"])
    ctx = Context.create(cfg, words_file=sample["words"], log=lambda *_: None)
    clips = process_vod(ctx, parse_url("https://www.twitch.tv/videos/123"), "en", downloader=dl)

    assert len(clips) == 1 and clips[0]["status"] == "review", clips
    assert len(dl.sections) == 1                                # video fetched only for the shortlist
    a, b = dl.sections[0]
    assert a <= BURST_START <= b and b - a < 60
    info = ffmpeg.probe(clips[0]["path"])
    assert (info["width"], info["height"]) == (1080, 1920)
    row = ctx.conn.execute("SELECT channel, platform FROM streams").fetchone()
    assert tuple(row) == ("teststreamer", "twitch")


def test_vod_range_keeps_vod_time(cfg, tmp_path):
    cfg.data["paths"]["vods"] = str(tmp_path / "vods")
    sample = make_sample(tmp_path / "sample")
    dl = FakeDownloader(sample["video"])
    ctx = Context.create(cfg, words_file=sample["words"], log=lambda *_: None)
    process_vod(ctx, parse_url("https://www.twitch.tv/videos/123"), "en", start=20.0, end=95.0, downloader=dl)
    peak = ctx.conn.execute("SELECT peak FROM moments ORDER BY score DESC").fetchone()[0]
    assert abs(peak - (BURST_START + 2.5)) <= 5                 # times are VOD times, not audio-file times
