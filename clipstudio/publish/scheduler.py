"""Posting scheduler with hard account-safety rules.

When you approve a clip, every chosen platform gets a posting slot:
  - never more than the daily cap per platform per account set (1/day while
    a new account warms up)
  - at least `min_gap_hours` between two posts on the same account
  - inside that language's best posting windows (local time on this computer)
  - a little random jitter, so posts never look clockwork-regular
  - never to a paused account (pause it the moment a platform warns you)

One account per platform per language: the English and Hinglish sets are
separate, and the same file never goes to two accounts on one platform.

Phase 1 posting is by hand, so the schedule is your to-do list in the
dashboard's "Post queue" (use the platform's own scheduling if a slot is
at an awkward hour).
"""
from __future__ import annotations

import random
import sqlite3
import time
from dataclasses import dataclass

from ..core import db as dbmod
from ..core.config import Config

PLATFORMS = ("youtube", "tiktok", "instagram", "x")
LANGUAGES = ("en", "hinglish")


class ScheduleError(ValueError):
    pass


@dataclass
class Account:
    id: int
    platform: str
    language: str
    handle: str
    paused: bool
    pause_reason: str
    warmup_until: float

    @classmethod
    def from_row(cls, row) -> "Account":
        return cls(row["id"], row["platform"], row["language"], row["handle"] or "", bool(row["paused"]),
                   row["pause_reason"] or "", float(row["warmup_until"] or 0))

    def warming_up(self, at: float) -> bool:
        return at < self.warmup_until


# ---- accounts -------------------------------------------------------------------
def add_account(conn: sqlite3.Connection, cfg: Config, platform: str, language: str, handle: str,
                new_account: bool = True, now: float | None = None) -> int:
    now = time.time() if now is None else now
    if platform not in PLATFORMS or language not in LANGUAGES:
        raise ScheduleError("unknown platform or language")
    handle = handle.strip().lstrip("@")
    if not handle:
        raise ScheduleError("enter the account's handle")
    if conn.execute("SELECT 1 FROM accounts WHERE platform = ? AND language = ?", (platform, language)).fetchone():
        raise ScheduleError(f"you already have a {language} {platform} account - one per platform per language "
                            f"(more accounts on one device is what gets them restricted)")
    warmup = now + float(cfg.get("publish.warmup_days", 10)) * 86400 if new_account else 0.0
    return dbmod.insert(conn, "accounts", platform=platform, language=language, handle=handle,
                        daily_cap=int(cfg.get("publish.daily_cap", 3)), paused=0, warmup_until=warmup)


def accounts(conn: sqlite3.Connection) -> list[Account]:
    return [Account.from_row(r) for r in conn.execute("SELECT * FROM accounts ORDER BY language, platform")]


def account_for(conn: sqlite3.Connection, platform: str, language: str) -> Account | None:
    row = conn.execute("SELECT * FROM accounts WHERE platform = ? AND language = ?", (platform, language)).fetchone()
    return Account.from_row(row) if row else None


def set_paused(conn: sqlite3.Connection, cfg: Config, account_id: int, paused: bool, reason: str = "",
               now: float | None = None, rng: random.Random | None = None) -> None:
    """Pausing holds every scheduled post of that account; resuming gives them new slots."""
    dbmod.update(conn, "accounts", account_id, paused=1 if paused else 0, pause_reason=reason[:200] if paused else "")
    if paused:
        conn.execute("UPDATE posts SET status = 'held' WHERE account_id = ? AND status = 'scheduled'", (account_id,))
        conn.commit()
        return
    acct = Account.from_row(conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())
    for post in conn.execute("SELECT id FROM posts WHERE account_id = ? AND status = 'held' ORDER BY id",
                             (account_id,)).fetchall():
        when = next_slot(conn, cfg, acct.platform, acct.language, acct, now, rng)
        dbmod.update(conn, "posts", post["id"], status="scheduled", scheduled_at=when)


# ---- slots ------------------------------------------------------------------------
def _clock(value: str) -> float:
    hours, _, minutes = value.partition(":")
    return int(hours) * 3600 + int(minutes or 0) * 60


def windows(cfg: Config, language: str, now: float, days: int):
    """(start, end) unix times of the posting windows from today on, in order."""
    spec = (cfg.get("publish.windows", {}) or {}).get(language) or ["00:00-23:59"]
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    out = []
    for d in range(-1, days + 1):                  # -1: a window that started yesterday may still be open
        day = time.mktime(time.localtime(midnight + d * 86400 + 3 * 3600)[:3] + (0, 0, 0, 0, 0, -1))
        for w in spec:
            a, _, b = w.partition("-")
            start, end = day + _clock(a), day + _clock(b)
            if end <= start:                       # crosses midnight, e.g. 23:00-02:30
                end += 86400
            if end > now:
                out.append((start, end))
    return sorted(out)


def _day_key(t: float) -> tuple:
    return time.localtime(t)[:3]


def taken_times(conn: sqlite3.Connection, platform: str, language: str) -> list[float]:
    rows = conn.execute(
        "SELECT COALESCE(p.posted_at, p.scheduled_at) AS t FROM posts p JOIN clips c ON c.id = p.clip_id "
        "WHERE p.platform = ? AND c.language = ? AND p.status IN ('scheduled', 'posted') "
        "AND COALESCE(p.posted_at, p.scheduled_at) IS NOT NULL", (platform, language)).fetchall()
    return sorted(float(r["t"]) for r in rows)


def daily_cap(cfg: Config, account: Account | None, at: float) -> int:
    if account is not None and account.warming_up(at):
        return int(cfg.get("publish.warmup_cap", 1))
    return int(cfg.get("publish.daily_cap", 3))


def next_slot(conn: sqlite3.Connection, cfg: Config, platform: str, language: str, account: Account | None,
              now: float | None = None, rng: random.Random | None = None) -> float:
    """The earliest allowed posting time for one more post on this account."""
    now = time.time() if now is None else now
    rng = rng or random.Random()
    gap = float(cfg.get("publish.min_gap_hours", 2.5)) * 3600
    jitter = float(cfg.get("publish.jitter_minutes", 20)) * 60
    lead = 10 * 60                                  # give yourself at least 10 minutes
    taken = taken_times(conn, platform, language)
    days = int(cfg.get("publish.schedule_days_ahead", 7))

    def conflict(t: float) -> float | None:
        return next((x for x in taken if abs(x - t) < gap), None)

    def full(t: float) -> bool:
        return sum(1 for x in taken if _day_key(x) == _day_key(t)) >= daily_cap(cfg, account, t)

    for start, end in windows(cfg, language, now, days):
        t = max(start, now + lead)
        while t <= end:
            c = conflict(t)
            if c is not None:
                t = c + gap
                continue
            if full(t):
                break
            shifted = t + rng.uniform(0, jitter)
            if shifted <= end and conflict(shifted) is None and _day_key(shifted) == _day_key(t):
                t = shifted
            return round(t)
    raise ScheduleError(f"no free {language} {platform} slot in the next {days} days - the daily cap is full")


def schedule_clip(conn: sqlite3.Connection, cfg: Config, clip_id: int, language: str, platforms: list[str],
                  now: float | None = None, rng: random.Random | None = None) -> tuple[list[dict], list[str]]:
    """Creates one scheduled post per platform. Returns (scheduled posts, problems).
    Platforms whose account is paused (or that have no slot) are skipped with a reason."""
    scheduled, problems = [], []
    for platform in platforms:
        account = account_for(conn, platform, language)
        if account is not None and account.paused:
            problems.append(f"{platform}: account @{account.handle} is paused ({account.pause_reason or 'no reason given'})")
            continue
        try:
            when = next_slot(conn, cfg, platform, language, account, now, rng)
        except ScheduleError as e:
            problems.append(str(e))
            continue
        post_id = dbmod.insert(conn, "posts", clip_id=clip_id, platform=platform, scheduled_at=when,
                               status="scheduled", account_id=account.id if account else None)
        scheduled.append({"id": post_id, "platform": platform, "scheduled_at": when,
                          "account": account.handle if account else None,
                          "warming_up": bool(account and account.warming_up(when))})
    return scheduled, problems


def finish_clip_if_done(conn: sqlite3.Connection, clip_id: int) -> None:
    """A clip counts as posted once none of its posts are still waiting."""
    waiting = conn.execute("SELECT COUNT(*) FROM posts WHERE clip_id = ? AND status IN ('scheduled', 'held')",
                           (clip_id,)).fetchone()[0]
    posted = conn.execute("SELECT COUNT(*) FROM posts WHERE clip_id = ? AND status = 'posted'",
                          (clip_id,)).fetchone()[0]
    if not waiting and posted:
        dbmod.update(conn, "clips", clip_id, status="posted")
