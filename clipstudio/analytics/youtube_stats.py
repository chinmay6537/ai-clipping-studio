"""Automatic stats for YouTube posts via the YouTube Analytics API.

Uses the same Google login as uploads (`youtube-login`), which also asks for
read-only Analytics access. Works for YouTube posts you uploaded by hand too,
as long as you pasted the post link (youtube.com/shorts/<id>).

Fills views, likes, comments, shares and average % viewed. "Viewed vs swiped
away" is only shown in YouTube Studio - enter it by hand in Insights if you
want it in the retention score.
"""
from __future__ import annotations

import re
import sqlite3
import time

from ..core import db as dbmod
from ..core.config import Config

METRICS = "views,likes,comments,shares,averageViewPercentage"
VIDEO_ID = re.compile(r"(?:shorts/|watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})")


def video_id(url: str | None) -> str | None:
    match = VIDEO_ID.search(url or "")
    return match.group(1) if match else None


def analytics_for(cfg: Config, language: str):
    """An authorised YouTube Analytics client for this account set."""
    from googleapiclient.discovery import build

    from ..publish.youtube import credentials_for
    return build("youtubeAnalytics", "v2", credentials=credentials_for(cfg, language), cache_discovery=False)


def fetch(service, video_ids: list[str], start: str, end: str) -> dict[str, dict]:
    """{video_id: {"views": .., "likes": .., ...}} for up to 500 videos."""
    if not video_ids:
        return {}
    resp = service.reports().query(ids="channel==MINE", startDate=start, endDate=end, metrics=METRICS,
                                   dimensions="video", filters="video==" + ",".join(video_ids[:500])).execute()
    names = [h["name"] for h in resp.get("columnHeaders", [])]
    return {row[0]: dict(zip(names[1:], row[1:])) for row in resp.get("rows", []) or []}


def update_youtube_stats(cfg: Config, conn: sqlite3.Connection, service_factory=None, log=print,
                         now: float | None = None) -> int:
    """Refreshes stats of YouTube posts from the last 30 days. Returns how many were updated."""
    now = time.time() if now is None else now
    rows = conn.execute(
        "SELECT p.id, p.url, p.posted_at, c.language FROM posts p JOIN clips c ON c.id = p.clip_id "
        "WHERE p.platform = 'youtube' AND p.status = 'posted' AND p.url IS NOT NULL AND p.posted_at >= ?",
        (now - 30 * 86400,)).fetchall()
    by_language: dict[str, list] = {}
    for r in rows:
        vid = video_id(r["url"])
        if vid and r["posted_at"] <= now - 6 * 3600:          # YouTube needs a few hours to report anything
            by_language.setdefault(r["language"], []).append((r["id"], vid))
    factory = service_factory or (lambda language: analytics_for(cfg, language))
    start = time.strftime("%Y-%m-%d", time.gmtime(now - 31 * 86400))
    end = time.strftime("%Y-%m-%d", time.gmtime(now))
    updated = 0
    for language, posts in by_language.items():
        try:
            stats = fetch(factory(language), [vid for _, vid in posts], start, end)
        except Exception as e:                                 # login missing / expired, API error
            log(f"youtube stats ({language}): {str(e)[:200]}")
            continue
        for post_id, vid in posts:
            s = stats.get(vid)
            if not s:
                continue
            avg = s.get("averageViewPercentage")
            dbmod.update(conn, "posts", post_id, views=int(s.get("views") or 0), likes=int(s.get("likes") or 0),
                         comments=int(s.get("comments") or 0), shares=int(s.get("shares") or 0),
                         # Shorts loop, so this can pass 100%; the retention score caps it at 100.
                         avg_pct_viewed=min(100.0, float(avg)) if avg is not None else None, stats_at=now)
            updated += 1
    return updated
