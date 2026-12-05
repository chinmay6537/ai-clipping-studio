"""Unit tests for punch-ins, layouts, meme edits and the originality checklist."""
import re

import pytest

from clipstudio.core.models import ClipPlan, Segment, Word
from clipstudio.edit import layout, punch_in
from clipstudio.qa.originality import check_originality, edit_events


def test_zoom_curve_is_fast_in_hold_slow_out():
    times, z = [5.0], 1.12
    assert punch_in.zoom_at(4.9, times, z) == 1.0                     # nothing before the punch
    assert punch_in.zoom_at(5.0 + punch_in.RISE + 0.1, times, z) == z  # full zoom during the hold
    end = 5.0 + punch_in.RISE + punch_in.HOLD + punch_in.FALL
    assert punch_in.zoom_at(end + 0.01, times, z) == 1.0              # fully released
    assert 1.0 < punch_in.zoom_at(end - 0.3, times, z) < z            # easing out
    assert punch_in.RISE < punch_in.FALL                              # in faster than out
    assert all(punch_in.zoom_at(t / 30, times, z) <= z for t in range(300))


def test_emphasis_picks_loud_moments_with_a_gap_and_always_the_payoff():
    envelope = [-40.0] * 100                       # 20 s of quiet at 0.2 s steps
    for i in (30, 31, 32, 60):                     # loud at 6.0-6.4 s and 12.0 s
        envelope[i] = -8.0
    times = punch_in.emphasis_times(envelope, 0.2, payoff=16.0, min_gap=4.0)
    assert 16.0 in times
    assert len(times) == 3
    assert all(b - a >= 4.0 for a, b in zip(times, times[1:]))
    assert punch_in.emphasis_times([-30.0] * 50, 0.2, payoff=None) == []      # flat audio: no punches


def test_sendcmd_boxes_are_even_centred_and_never_bigger_than_the_frame(tmp_path):
    path = punch_in.write_sendcmd([1.0], 4.0, 30, 1080, 1920, 1.12, tmp_path / "punch.cmd")
    lines = path.read_text().strip().splitlines()
    assert lines and punch_in.write_sendcmd([], 4.0, 30, 1080, 1920, 1.12, tmp_path / "none.cmd") is None
    widths = []
    for line in lines:
        box = {name: int(value) for name, value in re.findall(r"crop@punch ([whxy]) (\d+)", line)}
        w, h, x, y = box["w"], box["h"], box["x"], box["y"]
        assert w % 2 == 0 and h % 2 == 0 and w <= 1080 and h <= 1920
        assert x == (1080 - w) // 2 and y == (1920 - h) // 2
        widths.append(w)
    assert abs(min(widths) - 1080 / 1.12) <= 2                        # reaches the full 12% push


def test_layout_choice(cfg):
    box = {"x": 0.02, "y": 0.7, "w": 0.2, "h": 0.28}
    assert layout.choose_layout(cfg, box) == "facecam_split"          # config says "auto"
    assert layout.choose_layout(cfg, None) == "blur_fill"
    assert not layout.valid_box({"x": 0.9, "y": 0.1, "w": 0.3, "h": 0.2})    # runs off the frame
    assert not layout.valid_box({"x": 0, "y": 0, "w": 0.95, "h": 0.95})      # that is the whole screen
    assert "vstack" in layout.layout_filter("facecam_split", 1080, 1920, box)


def good_plan():
    return ClipPlan(source="x.mp4", segments=[Segment(72, 73), Segment(50, 60), Segment(62, 78)],
                    words=[Word(1.2, 1.5, "no"), Word(1.6, 1.9, "way")], peak_clip_time=12.0,
                    credit="twitch.tv/someone", cold_open=True, hook_text="He had ONE job",
                    hook_seconds=3.0, voice_path="voice.mp3", voice_seconds=2.4, punch_times=[12.0])


def test_originality_passes_a_properly_edited_clip(cfg):
    plan = good_plan()
    assert edit_events(plan) == 4                 # 1 punch-in + 1 jump cut + cold open + hook
    result = check_originality(plan, cfg, raw_window=(47.5, 80.5), had_speech=True)
    assert result["passed"], result


def test_originality_blocks_a_raw_reupload(cfg):
    raw = ClipPlan(source="x.mp4", segments=[Segment(47.5, 80.5)], words=[], peak_clip_time=25.0)
    result = check_originality(raw, cfg, raw_window=(47.5, 80.5), had_speech=True)
    assert not result["passed"]
    failed = {name for name, c in result["checks"].items() if not c["ok"]}
    assert failed == {"hook_present", "captions_present", "edit_events", "story_cut",
                      "credit_present", "voice_present"}


def test_scream_only_clip_does_not_need_captions(cfg):
    plan = good_plan()
    plan.words = []
    assert check_originality(plan, cfg, (47.5, 80.5), had_speech=False)["checks"]["captions_present"]["ok"]


def test_facecam_split_renders_for_real(cfg, tmp_path):
    """Renders a short clip with the facecam on top, a hook, a punch-in and
    a caption, and checks the output file."""
    from clipstudio.core import ffmpeg
    from clipstudio.edit.render import render_clip
    from tests.sample import make_sample

    sample = make_sample(tmp_path / "sample")
    plan = ClipPlan(source=str(sample["video"]), segments=[Segment(60, 66)],
                    words=[Word(1.0, 1.4, "no"), Word(1.5, 1.9, "way")], peak_clip_time=3.0,
                    credit="twitch.tv/someone", layout="facecam_split",
                    facecam={"x": 0.02, "y": 0.68, "w": 0.22, "h": 0.3},
                    hook_text="He had ONE job", hook_seconds=2.5, punch_times=[3.0])
    out = render_clip(plan, tmp_path / "split.mp4", cfg, tmp_path / "work")
    info = ffmpeg.probe(str(out))
    assert (info["width"], info["height"]) == (1080, 1920)
    assert abs(info["duration"] - 6.0) < 0.3 and info["has_audio"]



def test_meme_plan_for_a_payoff(cfg):
    from clipstudio.edit import meme
    plan = good_plan()
    plan.moment_type, plan.peak_clip_time = "crash_or_explosion", 12.0
    meme.plan_memes(cfg, plan, seed=1)
    assert plan.freeze_at == 12.0 and plan.freeze_seconds == cfg.get("edit.meme.freeze_seconds")
    assert plan.emoji and plan.emoji["name"] in meme.EMOJI_FOR["crash_or_explosion"] and plan.emoji["t"] == 12.0
    assert {e["name"] for e in plan.sfx} == {"whoosh", "rewind", "impact", "pop"}
    assert meme.shake_final_times(plan) == [round(meme.to_final_time(12.0, plan) + plan.freeze_seconds, 3)]
    saved = (plan.ramp_end - plan.ramp_start) * (1 - 1 / plan.ramp_speed)          # the build-up was sped up
    assert meme.to_final_time(5.0, plan) == 5.0
    assert meme.to_final_time(13.0, plan) == pytest.approx(13.0 - saved + plan.freeze_seconds)
    base = sum(s.duration for s in plan.segments)
    assert plan.duration == pytest.approx(base - saved + plan.freeze_seconds)
    plan.memes = False
    meme.plan_memes(cfg, plan)
    assert plan.freeze_at is None and not plan.sfx and plan.emoji is None and plan.duration == pytest.approx(base)


def test_no_freeze_when_the_payoff_is_at_the_very_end(cfg):
    from clipstudio.edit import meme
    plan = good_plan()
    plan.moment_type, plan.peak_clip_time = "stunt", plan.duration - 0.3
    meme.plan_memes(cfg, plan)
    assert plan.freeze_at is None


def test_sound_effects_are_generated_once(cfg, tmp_path):
    from clipstudio.core import ffmpeg
    from clipstudio.edit import sfx
    cfg.data["paths"]["sfx"] = str(tmp_path / "sfx")
    for name in sfx.RECIPES:
        path = sfx.sfx_path(name, cfg)
        info = ffmpeg.probe(str(path))
        assert info["has_audio"] and 0.05 < info["duration"] < 1.0
    assert sfx.sfx_path("unknown", cfg) is None


def test_shake_moves_the_crop_but_stays_inside_the_frame(tmp_path):
    path = punch_in.write_sendcmd([], 3.0, 30, 1080, 1920, 1.12, tmp_path / "s.cmd", shakes=[1.0])
    boxes = [{k: int(v) for k, v in re.findall(r"crop@punch ([whxy]) (\d+)", line)} for line in path.read_text().splitlines()]
    assert len({(b["x"], b["y"]) for b in boxes}) > 3                # it actually shakes
    assert all(0 <= b["x"] <= 1080 - b["w"] and 0 <= b["y"] <= 1920 - b["h"] for b in boxes)


def test_speed_ramp_and_freeze_render_in_sync(cfg, tmp_path):
    import json
    import subprocess

    from clipstudio.core import ffmpeg
    from clipstudio.edit import meme
    from clipstudio.edit.render import render_clip
    from tests.sample import make_sample

    sample = make_sample(tmp_path / "sample")
    plan = ClipPlan(source=str(sample["video"]), segments=[Segment(50, 53), Segment(58, 76)], words=[],
                    peak_clip_time=15.0, credit="twitch.tv/x", hook_text="Wait for it", hook_seconds=2.5,
                    moment_type="crash_or_explosion")
    meme.plan_memes(cfg, plan, seed=1)
    assert plan.ramp_start is not None and plan.freeze_at == 15.0
    out = render_clip(plan, tmp_path / "ramp.mp4", cfg, tmp_path / "work")
    streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration",
                                         "-of", "json", str(out)], stdout=subprocess.PIPE, check=True).stdout)["streams"]
    lengths = {s["codec_type"]: float(s["duration"]) for s in streams}
    assert abs(lengths["video"] - plan.duration) < 0.15            # planned and rendered length agree
    assert abs(lengths["audio"] - lengths["video"]) < 0.15         # sound stays in sync after the ramp
    assert ffmpeg.probe(str(out))["width"] == 1080
