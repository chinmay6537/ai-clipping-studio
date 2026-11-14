"""Paid clipping campaigns (Whop Content Rewards, Vyro, Clipping.net, ...).

You enter each campaign's brief once. Clips from its streamers then follow
the brief automatically: length rules shape the cut, required text/tags go
into every caption, and the QA gate blocks anything the campaign would
reject (most lost money is rejected clips, not bad edits).
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import asdict, dataclass, field

from ..core import db as dbmod


@dataclass
class Campaign:
    name: str
    marketplace: str = ""                 # Whop, Vyro, Clipping.net, ...
    rate_per_1k: float = 0.0              # USD per 1,000 verified views
    min_payout: float = 0.0
    max_payout: float = 0.0
    streamers: list[str] = field(default_factory=list)
    required_tags: list[str] = field(default_factory=list)
    required_text: str = ""
    required_mentions: list[str] = field(default_factory=list)
    allowed_platforms: list[str] = field(default_factory=list)   # empty = all
    languages: list[str] = field(default_factory=list)           # empty = all
    min_seconds: float = 0.0
    max_seconds: float = 0.0
    budget: float = 0.0
    deadline: str = ""                    # YYYY-MM-DD, empty = no deadline
    id: int | None = None

    RULE_FIELDS = ("streamers", "required_tags", "required_text", "required_mentions", "allowed_platforms",
                   "languages", "min_seconds", "max_seconds", "budget")

    @classmethod
    def from_row(cls, row) -> "Campaign":
        rules = dbmod.loads(row["rules"], {}) or {}
        return cls(name=row["name"], marketplace=row["platform"] or "", rate_per_1k=row["rate_per_1k"] or 0,
                   min_payout=row["min_payout"] or 0, max_payout=row["max_payout"] or 0,
                   deadline=row["deadline"] or "", id=row["id"],
                   **{k: rules[k] for k in cls.RULE_FIELDS if k in rules})

    def active(self, today: str | None = None) -> bool:
        today = today or time.strftime("%Y-%m-%d")
        return not self.deadline or self.deadline >= today

    def as_dict(self) -> dict:
        return asdict(self)


def create(conn: sqlite3.Connection, campaign: Campaign) -> int:
    rules = {k: getattr(campaign, k) for k in Campaign.RULE_FIELDS}
    rules["streamers"] = [s.strip().lower() for s in campaign.streamers if s.strip()]
    return dbmod.insert(conn, "campaigns", name=campaign.name, platform=campaign.marketplace,
                        rate_per_1k=campaign.rate_per_1k, min_payout=campaign.min_payout,
                        max_payout=campaign.max_payout, rules=rules, deadline=campaign.deadline)


def get(conn: sqlite3.Connection, campaign_id: int | None) -> Campaign | None:
    if not campaign_id:
        return None
    row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    return Campaign.from_row(row) if row else None


def all_campaigns(conn: sqlite3.Connection) -> list[Campaign]:
    return [Campaign.from_row(r) for r in conn.execute("SELECT * FROM campaigns ORDER BY id DESC")]


def find_for(conn: sqlite3.Connection, channel: str, language: str) -> Campaign | None:
    """The active campaign that covers this streamer (and language), if any."""
    channel = (channel or "").lower()
    for c in all_campaigns(conn):
        if c.active() and channel in c.streamers and (not c.languages or language in c.languages):
            return c
    return None


def length_overrides(campaign: Campaign | None) -> dict:
    """Story-cut length rules for a campaign clip (campaign rules win)."""
    if campaign is None:
        return {}
    out = {}
    if campaign.min_seconds:
        out["story.min_seconds"] = float(campaign.min_seconds)
    if campaign.max_seconds:
        out["story.max_seconds"] = float(campaign.max_seconds)
    return out


def problems(campaign: Campaign | None, duration: float, platforms: list[str], texts: dict) -> list[str]:
    """Everything that would get this clip rejected by the campaign."""
    if campaign is None:
        return []
    out = []
    if not campaign.active():
        out.append(f"campaign '{campaign.name}' ended on {campaign.deadline}")
    if campaign.min_seconds and duration < campaign.min_seconds - 0.5:
        out.append(f"clip is {duration:.0f}s, campaign minimum is {campaign.min_seconds:.0f}s")
    if campaign.max_seconds and duration > campaign.max_seconds + 0.5:
        out.append(f"clip is {duration:.0f}s, campaign maximum is {campaign.max_seconds:.0f}s")
    allowed = [p.lower() for p in campaign.allowed_platforms]
    for p in platforms:
        if allowed and p not in allowed:
            out.append(f"campaign does not allow {p}")
    for p, t in texts.items():
        body = (t.get("title", "") + "\n" + t.get("text", "")).lower()
        for tag in campaign.required_tags:
            if "#" + tag.lstrip("#").lower() not in body:
                out.append(f"{p}: required tag #{tag.lstrip('#')} is missing")
        if campaign.required_text and campaign.required_text.lower() not in body:
            out.append(f"{p}: required text is missing")
    return out
