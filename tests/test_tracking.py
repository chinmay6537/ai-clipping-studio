"""Action tracking for the focus layout."""
import subprocess

from clipstudio.core import ffmpeg
from clipstudio.core.models import ClipPlan, Segment
from clipstudio.edit import tracking
from clipstudio.edit.render import render_clip
from tests.sample import make_sample


def moving_box_video(path, seconds=4):
    """A white box sliding from left to right on black."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=black:s=320x180:r=25:d={seconds}",
                    "-f", "lavfi", "-i", f"color=white:s=24x60:r=25:d={seconds}",
                    "-filter_complex", "[0][1]overlay=x='10+t*70':y=60", "-c:v", "libx264", "-preset", "ultrafast",
                    str(path)], check=True)
    return path


def test_motion_centre_follows_the_box(tmp_path):
    video = moving_box_video(tmp_path / "box.mp4")
    centres = [c for _, c in tracking.motion_centres(str(video), 0, 4) if c is not None]
    assert len(centres) > 10
    assert centres[-1] > centres[0] + 0.4                       # it moved right with the box
    assert all(b >= a - 0.08 for a, b in zip(centres, centres[1:]))   # and never jumped back


def test_camera_glides_with_a_speed_limit():
    jumpy = [(i / 5, 1.0 if i % 2 else 0.0) for i in range(30)]
    path = tracking.smooth_path(jumpy, max_speed=0.2)
    for (t1, a), (t2, b) in zip(path, path[1:]):
        assert abs(b - a) <= 0.2 * (t2 - t1) + 1e-6
    still = tracking.smooth_path([(i / 5, None) for i in range(10)])
    assert all(c == 0.5 for _, c in still)                      # no motion -> stays centred


def test_focus_layout_renders(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    plan = ClipPlan(source=str(sample["video"]), segments=[Segment(60, 66)], words=[], peak_clip_time=3.0,
                    credit="twitch.tv/x", layout="focus")
    plan.focus_path = [[0.0, 0.2], [2.0, 0.8], [4.0, 0.5]]
    out = render_clip(plan, tmp_path / "focus.mp4", cfg, tmp_path / "work")
    info = ffmpeg.probe(str(out))
    assert (info["width"], info["height"]) == (1080, 1920) and abs(info["duration"] - 6) < 0.3
    lines = (tmp_path / "work" / "focus.cmd").read_text().splitlines()
    assert len(lines) == 2 and "crop@focus x" in lines[0]
