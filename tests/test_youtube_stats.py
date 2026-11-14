"""Automatic YouTube stats, with a stand-in for the Analytics API."""
from clipstudio.analytics.youtube_stats import update_youtube_stats, video_id
from clipstudio.core import db as dbmod

NOW = 1_800_000_000.0


class FakeAnalytics:
    def __init__(self, rows, fail=False):
        self.rows, self.fail, self.queries = rows, fail, []

    def reports(self):
        return self

    def query(self, **params):
        self.queries.append(params)
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("login expired")
        return {"columnHeaders": [{"name": n} for n in ("video", "views", "likes", "comments", "shares",
                                                        "averageViewPercentage")], "rows": self.rows}


def setup(conn, url, posted_at, platform="youtube"):
    clip = dbmod.insert(conn, "clips", status="posted", language="en")
    return dbmod.insert(conn, "posts", clip_id=clip, platform=platform, status="posted", url=url, posted_at=posted_at)


def test_video_ids_from_links():
    assert video_id("https://youtube.com/shorts/abcdefghijk") == "abcdefghijk"
    assert video_id("https://www.youtube.com/watch?v=ABCDEFGHIJK&t=3") == "ABCDEFGHIJK"
    assert video_id("https://youtu.be/AbCdEfGhIjK") == "AbCdEfGhIjK"
    assert video_id("https://tiktok.com/@x/video/1") is None


def test_stats_are_filled_in(cfg):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    a = setup(conn, "https://youtube.com/shorts/aaaaaaaaaaa", NOW - 86400)
    fresh = setup(conn, "https://youtube.com/shorts/bbbbbbbbbbb", NOW - 600)         # too new to have stats
    tiktok = setup(conn, "https://tiktok.com/@me/video/1", NOW - 86400, "tiktok")
    fake = FakeAnalytics([["aaaaaaaaaaa", 15400, 900, 41, 77, 118.5]])
    assert update_youtube_stats(cfg, conn, lambda lang: fake, log=lambda *_: None, now=NOW) == 1
    q = fake.queries[0]
    assert q["ids"] == "channel==MINE" and q["filters"] == "video==aaaaaaaaaaa" and q["dimensions"] == "video"
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (a,)).fetchone()
    assert (row["views"], row["likes"], row["comments"], row["shares"]) == (15400, 900, 41, 77)
    assert row["avg_pct_viewed"] == 100.0                                            # looping Shorts capped
    for other in (fresh, tiktok):
        assert conn.execute("SELECT views FROM posts WHERE id = ?", (other,)).fetchone()[0] is None


def test_api_errors_are_logged_not_raised(cfg):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    setup(conn, "https://youtube.com/shorts/aaaaaaaaaaa", NOW - 86400)
    messages = []
    assert update_youtube_stats(cfg, conn, lambda lang: FakeAnalytics([], fail=True), log=messages.append,
                                now=NOW) == 0
    assert "login expired" in messages[0]
