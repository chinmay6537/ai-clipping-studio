"""Scheduler tests: caps, spacing, windows, warm-up and pausing are enforced."""
import random
import time

import pytest

from clipstudio.core import db as dbmod
from clipstudio.publish import scheduler

# A fixed "now": Tue 2026-11-17 10:00 local time.
NOW = time.mktime((2026, 11, 17, 10, 0, 0, 0, 0, -1))


def local(t):
    lt = time.localtime(t)
    return lt.tm_mday, lt.tm_hour * 60 + lt.tm_min


@pytest.fixture
def conn(tmp_path):
    return dbmod.connect(tmp_path / "s.db")


def clip(conn, language="hinglish"):
    return dbmod.insert(conn, "clips", status="review", language=language)


def in_windows(cfg, language, t):
    return any(a <= t <= b for a, b in scheduler.windows(cfg, language, NOW - 86400, 10))


def test_daily_cap_spacing_and_windows(cfg, conn):
    rng = random.Random(1)
    times = []
    for _ in range(5):
        posts, problems = scheduler.schedule_clip(conn, cfg, clip(conn), "hinglish", ["tiktok"], now=NOW, rng=rng)
        assert not problems
        times.append(posts[0]["scheduled_at"])
    times.sort()
    days = [local(t)[0] for t in times]
    cap = cfg.get("publish.daily_cap")
    assert all(days.count(d) <= cap for d in set(days))                   # never more than the cap per day
    assert days.count(17) == cap                                          # today fills first...
    assert all(b - a >= cfg.get("publish.min_gap_hours") * 3600 for a, b in zip(times, times[1:]))
    assert all(in_windows(cfg, "hinglish", t) for t in times)             # always inside a posting window
    assert all(t >= NOW + 600 for t in times)


def test_languages_and_platforms_have_separate_limits(cfg, conn):
    rng = random.Random(2)
    a, _ = scheduler.schedule_clip(conn, cfg, clip(conn, "en"), "en", ["tiktok", "youtube"], now=NOW, rng=rng)
    b, _ = scheduler.schedule_clip(conn, cfg, clip(conn, "hinglish"), "hinglish", ["tiktok"], now=NOW, rng=rng)
    assert len(a) == 2 and len(b) == 1
    assert all(in_windows(cfg, "en", p["scheduled_at"]) for p in a)


def test_new_accounts_warm_up_slowly(cfg, conn):
    scheduler.add_account(conn, cfg, "tiktok", "hinglish", "@desiclips", new_account=True, now=NOW)
    rng = random.Random(3)
    times = [scheduler.schedule_clip(conn, cfg, clip(conn), "hinglish", ["tiktok"], now=NOW, rng=rng)[0][0]
             for _ in range(3)]
    days = [local(p["scheduled_at"])[0] for p in times]
    assert len(set(days)) == 3                                            # one post a day while warming up
    assert all(p["warming_up"] and p["account"] == "desiclips" for p in times)


def test_one_account_per_platform_per_language(cfg, conn):
    scheduler.add_account(conn, cfg, "youtube", "en", "clipsA", now=NOW)
    with pytest.raises(scheduler.ScheduleError, match="already have"):
        scheduler.add_account(conn, cfg, "youtube", "en", "clipsB", now=NOW)
    scheduler.add_account(conn, cfg, "youtube", "hinglish", "clipsB", now=NOW)   # other language is fine
    with pytest.raises(scheduler.ScheduleError):
        scheduler.add_account(conn, cfg, "myspace", "en", "x", now=NOW)


def test_paused_account_holds_posts_and_resume_reschedules(cfg, conn):
    acct = scheduler.add_account(conn, cfg, "instagram", "hinglish", "desi", new_account=False, now=NOW)
    rng = random.Random(4)
    posted, _ = scheduler.schedule_clip(conn, cfg, clip(conn), "hinglish", ["instagram", "tiktok"], now=NOW, rng=rng)
    assert {p["platform"] for p in posted} == {"instagram", "tiktok"}

    scheduler.set_paused(conn, cfg, acct, True, "Instagram warning: unoriginal content", now=NOW, rng=rng)
    held = conn.execute("SELECT status FROM posts WHERE account_id = ?", (acct,)).fetchone()["status"]
    assert held == "held"
    blocked, problems = scheduler.schedule_clip(conn, cfg, clip(conn), "hinglish", ["instagram"], now=NOW, rng=rng)
    assert blocked == [] and "paused" in problems[0] and "unoriginal" in problems[0]

    scheduler.set_paused(conn, cfg, acct, False, now=NOW + 3 * 86400, rng=rng)
    row = conn.execute("SELECT status, scheduled_at FROM posts WHERE account_id = ?", (acct,)).fetchone()
    assert row["status"] == "scheduled" and row["scheduled_at"] >= NOW + 3 * 86400


def test_window_across_midnight(cfg):
    cfg.data["publish"]["windows"] = {"en": ["23:00-02:00"]}
    spans = scheduler.windows(cfg, "en", NOW, 2)
    start, end = spans[0]
    assert local(start) == (17, 23 * 60) and local(end) == (18, 2 * 60)


def test_clip_is_posted_when_nothing_is_waiting(cfg, conn):
    cid = clip(conn)
    posts, _ = scheduler.schedule_clip(conn, cfg, cid, "hinglish", ["tiktok", "x"], now=NOW, rng=random.Random(5))
    dbmod.update(conn, "posts", posts[0]["id"], status="posted", posted_at=NOW + 3600, url="https://x")
    scheduler.finish_clip_if_done(conn, cid)
    assert conn.execute("SELECT status FROM clips WHERE id = ?", (cid,)).fetchone()[0] == "review"
    dbmod.update(conn, "posts", posts[1]["id"], status="skipped")
    scheduler.finish_clip_if_done(conn, cid)
    assert conn.execute("SELECT status FROM clips WHERE id = ?", (cid,)).fetchone()[0] == "posted"
