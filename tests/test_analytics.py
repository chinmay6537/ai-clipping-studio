"""Analytics + learning loop tests on a made-up history of posts."""
import time

import pytest

from clipstudio.analytics import learn, report
from clipstudio.core import db as dbmod
from clipstudio.core.config import load_config
from clipstudio.hooks import engine

NOW = time.time()


def add_post(conn, *, archetype, retention, views, language="en", streamer="alpha", duration=22.0,
             moment="crash_or_explosion", status="posted", platform="tiktok", earnings=None):
    stream = dbmod.insert(conn, "streams", platform="twitch", channel=streamer)
    moment_id = dbmod.insert(conn, "moments", stream_id=stream, moment_type=moment)
    hooks = [{"template_id": f"{archetype}_x", "archetype": archetype, "text": "h", "voice": "v", "score": 50}]
    clip = dbmod.insert(conn, "clips", moment_id=moment_id, status="posted", language=language, duration=duration,
                        hooks=hooks, plan={"hook_index": 0, "voice_path": "v.mp3", "freeze_at": 5.0})
    return dbmod.insert(conn, "posts", clip_id=clip, platform=platform, status=status, posted_at=NOW - 86400,
                        views=views, hold_3s=retention, completion=retention - 10, earnings=earnings)


@pytest.fixture
def history(cfg):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    for _ in range(5):
        add_post(conn, archetype="stakes", retention=80, views=20000, streamer="alpha", earnings=5.0)
        add_post(conn, archetype="question", retention=50, views=3000, streamer="beta", duration=40)
    add_post(conn, archetype="stakes", retention=90, views=1, status="scheduled")     # not posted: ignored
    return conn


def test_report_groups_by_what_matters(history):
    r = report.build_report(history)
    assert r["posts"] == 10 and r["posts_with_stats"] == 10 and r["total_views"] == 5 * 23000
    assert r["total_earnings"] == 25.0
    best = r["by"]["archetype"][0]
    assert best["key"] == "stakes" and best["retention"] == 75.0 and best["avg_views"] == 20000
    assert {g["key"] for g in r["by"]["length"]} == {"under 30s", "under 45s"}
    assert r["by"]["voice"][0]["key"] == "AI voice" and r["by"]["memes"][0]["key"] == "meme edits"


def test_learning_favours_the_archetype_that_retains(cfg, history):
    suggestions = learn.suggest(cfg, history)
    weights = next(s for s in suggestions if s["key"] == "hooks.archetype_weights.en")["value"]
    assert weights["stakes"] > 1 > weights["question"]
    assert 0.6 <= weights["question"] and weights["stakes"] <= 1.6
    assert any(s["key"] == "story.max_seconds" for s in suggestions)          # short clips retain better here
    assert any(s["key"] is None and "alpha" in s["reason"] for s in suggestions)   # watchlist advice


def test_applied_changes_load_on_next_start_and_steer_hooks(cfg, history, tmp_path):
    path = learn.apply(cfg, [s for s in learn.suggest(cfg, history) if s["key"]])
    assert "_why" in path.read_text()
    fresh = load_config(overrides={"learning.file": str(path)})
    assert fresh.get("hooks.archetype_weights.en.stakes") > 1
    assert fresh.get("story.max_seconds") == 40.0
    # The hook engine uses the learned weights for that language.
    picked = engine.pick_templates(engine.load_library(fresh), "crash_or_explosion", "en", set(),
                                   fresh.get("hooks.archetype_weights.en"), __import__("random").Random(1))
    assert picked[0]["archetype"] == "stakes"


def test_approval_rate_makes_detection_pickier(cfg):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    for i in range(24):
        dbmod.insert(conn, "clips", status="rejected" if i % 5 else "approved", reject_reason="boring / no payoff")
    a = report.approval(conn)
    assert a["approval_rate"] == 21 and a["reject_reasons"][0]["reason"] == "boring / no payoff"
    change = next(s for s in learn.suggest(cfg, conn) if s["key"] == "detect.min_virality")
    assert change["value"] == cfg.get("detect.min_virality") + 5


def test_no_suggestions_without_enough_data(cfg):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    add_post(conn, archetype="stakes", retention=80, views=100)
    assert learn.suggest(cfg, conn) == []
