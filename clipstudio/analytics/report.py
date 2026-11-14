"""Analytics: what actually works, from your posts' numbers.

Stats come from you (the dashboard's Insights tab; numbers from YouTube
Studio / TikTok / Instagram insights) until the platform APIs are connected.

Retention is the goal, so every post gets one retention score (0-100): the
average of whichever of these you entered -
  viewed vs swiped away %   (YouTube Shorts)
  3-second hold %           (TikTok / Reels)
  average % viewed
  completion %
"""
from __future__ import annotations

import sqlite3
import statistics
import time

from ..core import db as dbmod

STAT_FIELDS = ("views", "viewed_vs_swiped", "avg_pct_viewed", "hold_3s", "completion", "likes", "comments",
               "shares", "earnings")
RETENTION_FIELDS = ("viewed_vs_swiped", "hold_3s", "avg_pct_viewed", "completion")


def retention(row) -> float | None:
    values = [float(row[f]) for f in RETENTION_FIELDS if row[f] is not None]
    return round(sum(values) / len(values), 1) if values else None


def length_bucket(seconds: float) -> str:
    for limit in (20, 30, 45):
        if seconds < limit:
            return f"under {limit}s"
    return "45s+"


def hour_bucket(unix: float | None) -> str:
    if not unix:
        return "unknown"
    h = time.localtime(unix).tm_hour
    start = h - h % 3
    return f"{start:02d}-{start + 3:02d}h"


def post_rows(conn: sqlite3.Connection, days: int = 60) -> list[dict]:
    """One flat dict per posted post, with everything a report can group by."""
    since = time.time() - days * 86400
    rows = conn.execute(
        "SELECT p.*, c.language, c.duration, c.plan, c.hooks, c.campaign_id, m.moment_type, s.channel, "
        "s.platform AS source_platform FROM posts p JOIN clips c ON c.id = p.clip_id "
        "LEFT JOIN moments m ON m.id = c.moment_id LEFT JOIN streams s ON s.id = m.stream_id "
        "WHERE p.status = 'posted' AND COALESCE(p.posted_at, p.scheduled_at) >= ?", (since,)).fetchall()
    out = []
    for r in rows:
        plan = dbmod.loads(r["plan"], {}) or {}
        hooks = dbmod.loads(r["hooks"], []) or []
        index = plan.get("hook_index", 0)
        hook = hooks[index] if index < len(hooks) else {}
        out.append({
            "post_id": r["id"], "clip_id": r["clip_id"], "platform": r["platform"], "language": r["language"],
            "streamer": r["channel"] or "unknown", "moment_type": r["moment_type"] or "unknown",
            "archetype": hook.get("archetype", "unknown"), "template_id": hook.get("template_id", ""),
            "voice": "AI voice" if plan.get("voice_path") else "no voice",
            "memes": "meme edits" if plan.get("freeze_at") is not None or plan.get("emoji") else "no meme edits",
            "length": length_bucket(float(r["duration"] or 0)), "hour": hour_bucket(r["posted_at"]),
            "campaign_id": r["campaign_id"],
            "views": r["views"], "earnings": r["earnings"], "retention": retention(r),
            "has_stats": any(r[f] is not None for f in STAT_FIELDS),
        })
    return out


def group(rows: list[dict], key: str, min_posts: int = 1) -> list[dict]:
    """Averages per value of `key`, best retention first."""
    buckets: dict[str, list[dict]] = {}
    for r in rows:
        if r["has_stats"]:
            buckets.setdefault(str(r[key]), []).append(r)
    out = []
    for value, items in buckets.items():
        if len(items) < min_posts:
            continue
        views = [r["views"] for r in items if r["views"] is not None]
        ret = [r["retention"] for r in items if r["retention"] is not None]
        out.append({"key": value, "posts": len(items),
                    "avg_views": round(statistics.fmean(views)) if views else None,
                    "median_views": round(statistics.median(views)) if views else None,
                    "retention": round(statistics.fmean(ret), 1) if ret else None,
                    "earnings": round(sum(r["earnings"] or 0 for r in items), 2)})
    return sorted(out, key=lambda g: (g["retention"] is None, -(g["retention"] or 0), -(g["avg_views"] or 0)))


def approval(conn: sqlite3.Connection, days: int = 60) -> dict:
    """How often you approve what reaches review, and why you reject."""
    since = time.time() - days * 86400
    counts = dict(conn.execute(
        "SELECT status, COUNT(*) FROM clips WHERE created_at >= ? GROUP BY status", (since,)).fetchall())
    approved = sum(counts.get(s, 0) for s in ("approved", "posted"))
    rejected = counts.get("rejected", 0)
    reasons = [dict(reason=r[0], count=r[1]) for r in conn.execute(
        "SELECT reject_reason, COUNT(*) FROM clips WHERE status = 'rejected' AND created_at >= ? "
        "GROUP BY reject_reason ORDER BY COUNT(*) DESC", (since,)).fetchall()]
    by_streamer = []
    for r in conn.execute(
            "SELECT s.channel, SUM(c.status IN ('approved','posted')) AS ok, SUM(c.status = 'rejected') AS bad "
            "FROM clips c JOIN moments m ON m.id = c.moment_id JOIN streams s ON s.id = m.stream_id "
            "WHERE c.created_at >= ? GROUP BY s.channel", (since,)).fetchall():
        total = (r["ok"] or 0) + (r["bad"] or 0)
        if total:
            by_streamer.append({"streamer": r["channel"], "reviewed": total,
                                "approval_rate": round(100 * (r["ok"] or 0) / total)})
    reviewed = approved + rejected
    return {"approved": approved, "rejected": rejected, "dropped": counts.get("dropped", 0),
            "blocked": counts.get("blocked", 0),
            "approval_rate": round(100 * approved / reviewed) if reviewed else None,
            "reject_reasons": reasons, "by_streamer": sorted(by_streamer, key=lambda x: -x["reviewed"])}


def campaigns(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for c in conn.execute("SELECT id, name, rate_per_1k FROM campaigns ORDER BY id DESC").fetchall():
        r = conn.execute("SELECT COUNT(*) AS posts, COALESCE(SUM(p.views), 0) AS views, "
                         "COALESCE(SUM(p.earnings), 0) AS earnings FROM posts p JOIN clips cl ON cl.id = p.clip_id "
                         "WHERE cl.campaign_id = ? AND p.status = 'posted'", (c["id"],)).fetchone()
        out.append({"campaign": c["name"], "posts": r["posts"], "views": r["views"],
                    "earnings": round(r["earnings"], 2),
                    "estimated": round(r["views"] / 1000 * (c["rate_per_1k"] or 0), 2)})
    return out


def build_report(conn: sqlite3.Connection, days: int = 60) -> dict:
    rows = post_rows(conn, days)
    with_stats = [r for r in rows if r["has_stats"]]
    views = [r["views"] for r in with_stats if r["views"] is not None]
    ret = [r["retention"] for r in with_stats if r["retention"] is not None]
    dims = ("platform", "language", "streamer", "moment_type", "archetype", "voice", "memes", "length", "hour")
    return {
        "days": days, "posts": len(rows), "posts_with_stats": len(with_stats),
        "total_views": sum(views), "avg_retention": round(statistics.fmean(ret), 1) if ret else None,
        "total_earnings": round(sum(r["earnings"] or 0 for r in with_stats), 2),
        "by": {d: group(rows, d) for d in dims},
        "approval": approval(conn, days), "campaigns": campaigns(conn),
    }
