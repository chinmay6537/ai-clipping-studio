"""Review actions shared by the dashboard and the Telegram bot, so both
follow exactly the same rules (campaign checks, scheduler limits, ...).
"""
from __future__ import annotations

import sqlite3
import time

from .campaigns import briefs
from .core import db as dbmod
from .core.config import Config
from .hooks import engine as hook_engine
from .publish import export_pack, scheduler
from .writer.metadata import PLATFORMS, platform_texts


class ReviewError(ValueError):
    """A review action that is not allowed (the message is shown to you)."""

    def __init__(self, message: str, not_found: bool = False):
        super().__init__(message)
        self.not_found = not_found


def clip_row(conn: sqlite3.Connection, clip_id: int):
    row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    if row is None:
        raise ReviewError("clip not found", not_found=True)
    return row


def build_texts(conn: sqlite3.Connection, cfg: Config, row, platforms: list[str]) -> dict:
    plan = dbmod.loads(row["plan"], {}) or {}
    return platform_texts(dbmod.loads(row["metadata"], {}) or {}, platforms, plan.get("credit", ""),
                          bool(plan.get("voice_path")), row["language"], cfg, briefs.get(conn, row["campaign_id"]))


def approve_clip(conn: sqlite3.Connection, cfg: Config, clip_id: int, platforms: list[str] | None = None) -> dict:
    """Checks the campaign rules, schedules each platform within the account
    limits, and builds the export pack. `platforms` None = your defaults."""
    row = clip_row(conn, clip_id)
    if row["status"] != "review":
        raise ReviewError(f"clip is '{row['status']}', only clips waiting for review can be approved")
    if platforms is None:
        platforms = list(cfg.get("publish.platforms", list(PLATFORMS)))
        campaign = briefs.get(conn, row["campaign_id"])
        if campaign and campaign.allowed_platforms:      # default to what the campaign allows
            platforms = [p for p in platforms if p in campaign.allowed_platforms]
    chosen = [p for p in platforms if p in PLATFORMS]
    if not chosen:
        raise ReviewError("pick at least one platform")
    campaign = briefs.get(conn, row["campaign_id"])
    plan = dbmod.loads(row["plan"], {}) or {}
    texts = build_texts(conn, cfg, row, chosen)
    teaser = float(cfg.get("story.cold_open_seconds", 1.0)) if plan.get("cold_open") else 0.0
    problems = briefs.problems(campaign, (row["duration"] or 0) - teaser, chosen, texts)
    if problems:
        raise ReviewError("campaign rules: " + "; ".join(problems))

    # The scheduler enforces caps, spacing, warm-up and paused accounts.
    scheduled, schedule_problems = scheduler.schedule_clip(conn, cfg, clip_id, row["language"], chosen)
    if not scheduled:
        raise ReviewError("nothing could be scheduled: " + "; ".join(schedule_problems))
    posted_to = [p["platform"] for p in scheduled]
    texts = {p: t for p, t in texts.items() if p in posted_to}
    clip = {"id": row["id"], "path": row["path"], "language": row["language"], "voice": bool(plan.get("voice_path"))}
    zip_path = export_pack.build(cfg, clip, texts, campaign)
    meta = dbmod.loads(row["metadata"], {}) or {}
    meta["texts"] = texts
    dbmod.update(conn, "clips", clip_id, status="approved", platforms=posted_to, approved_at=time.time(),
                 export_path=str(zip_path), metadata=meta)
    return {"ok": True, "scheduled": scheduled, "problems": schedule_problems, "texts": texts}


def reject_clip(conn: sqlite3.Connection, clip_id: int, reason: str) -> None:
    row = clip_row(conn, clip_id)
    if row["status"] not in ("review", "failed_qa", "dropped"):
        raise ReviewError(f"clip is '{row['status']}' and can no longer be rejected")
    dbmod.update(conn, "clips", clip_id, status="rejected", reject_reason=reason[:200])
    hook_engine.forget(conn, clip_id)               # its hook never reached an audience: free it again


def post_row(conn: sqlite3.Connection, post_id: int):
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if row is None:
        raise ReviewError("post not found", not_found=True)
    return row


def mark_posted(conn: sqlite3.Connection, post_id: int, url: str) -> None:
    row = post_row(conn, post_id)
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise ReviewError("paste the full post link (https://...)")
    dbmod.update(conn, "posts", post_id, status="posted", url=url, posted_at=time.time())
    scheduler.finish_clip_if_done(conn, row["clip_id"])


def skip_post(conn: sqlite3.Connection, post_id: int) -> None:
    row = post_row(conn, post_id)
    dbmod.update(conn, "posts", post_id, status="skipped")
    scheduler.finish_clip_if_done(conn, row["clip_id"])
