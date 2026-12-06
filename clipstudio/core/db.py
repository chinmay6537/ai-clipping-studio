"""SQLite storage. One file holds everything: streams, moments, clips,
posts, campaigns, accounts and the AI cost log.

Plain sqlite3 from the standard library - no ORM to learn.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS streams (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,           -- twitch | kick | youtube | file
    channel TEXT NOT NULL,            -- streamer handle, or file name for offline runs
    url TEXT,
    language TEXT,
    campaign_id INTEGER,
    blocked INTEGER DEFAULT 0,        -- 1 = streamer asked not to be clipped
    created_at REAL
);
CREATE TABLE IF NOT EXISTS moments (  -- every candidate, kept or rejected
    id INTEGER PRIMARY KEY,
    stream_id INTEGER,
    start REAL, end REAL, peak REAL,
    score REAL,                       -- combined detection score
    signals TEXT,                     -- JSON: chat_z, audio_z, ...
    cheap_score REAL, virality REAL,
    moment_type TEXT, why TEXT,
    status TEXT DEFAULT 'candidate',  -- candidate | shortlisted | kept | rejected
    created_at REAL
);
CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY,
    moment_id INTEGER,
    path TEXT,
    duration REAL,
    language TEXT DEFAULT 'en',
    hook TEXT, title TEXT,
    hooks TEXT,                       -- JSON: the top-3 hook options shown in review
    plan TEXT,                        -- JSON of the edit plan (segments, layout...)
    qa TEXT,                          -- JSON of QA results
    status TEXT DEFAULT 'review',     -- review | approved | rejected | posted | failed_qa
    reject_reason TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS hooks_used (  -- rotation memory: no repeated wording per account
    id INTEGER PRIMARY KEY,
    account_key TEXT,                 -- e.g. "en" (later "en:youtube")
    template_id TEXT, wording TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS inputs (   -- links pasted in the CLI / dashboard, picked up by the watcher
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    platform TEXT, kind TEXT,         -- kind: live | vod | unknown
    channel TEXT,
    language TEXT DEFAULT 'en',
    start REAL, end REAL,             -- optional VOD range in seconds
    status TEXT DEFAULT 'new',        -- new | watching | processing | done | failed
    note TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS telegram_sent (  -- what the Telegram bot already sent (no duplicates)
    id INTEGER PRIMARY KEY,
    kind TEXT,                        -- clip | post
    ref_id INTEGER, version INTEGER DEFAULT 1,
    chat_id INTEGER, message_id INTEGER,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS jobs (     -- "Create clips": one uploaded file or pasted link to clip
    id INTEGER PRIMARY KEY,
    kind TEXT,                        -- upload | link | live
    source TEXT,                      -- file path or URL
    title TEXT, language TEXT DEFAULT 'en',
    finder TEXT DEFAULT 'auto',       -- auto | transcript | spikes
    max_clips INTEGER DEFAULT 5,
    start REAL, end REAL,
    status TEXT DEFAULT 'queued',     -- queued | running | done | failed | watching
    stage TEXT, progress INTEGER DEFAULT 0, message TEXT,
    clip_ids TEXT,                    -- JSON list
    created_at REAL
);
CREATE TABLE IF NOT EXISTS channel_layout (  -- remembered facecam position per channel
    channel TEXT PRIMARY KEY,
    facecam TEXT,                     -- JSON {x, y, w, h} as fractions of the frame, or null
    created_at REAL
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    platform TEXT, language TEXT, handle TEXT,
    daily_cap INTEGER DEFAULT 2,
    paused INTEGER DEFAULT 0,         -- 1 = platform warned us, posting stopped
    created_at REAL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    clip_id INTEGER, account_id INTEGER,
    url TEXT, posted_at REAL,
    views INTEGER, avg_pct_viewed REAL, viewed_vs_swiped REAL
);
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY,
    name TEXT, platform TEXT,
    rate_per_1k REAL, min_payout REAL, max_payout REAL,
    rules TEXT,                       -- JSON: required tags/text, length limits, allowed platforms
    deadline TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS llm_usage (  -- one row per AI call, for the cost log and daily cap
    id INTEGER PRIMARY KEY,
    task TEXT, model TEXT,
    input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
    cost_usd REAL, created_at REAL
);
"""


# Columns added after the first release. connect() adds any that are missing,
# so an existing data/studio.db keeps working after an upgrade.
MIGRATIONS = [
    ("clips", "campaign_id", "INTEGER"),
    ("clips", "metadata", "TEXT"),           # JSON from the writer: title, caption, hashtags, question
    ("clips", "platforms", "TEXT"),          # JSON list chosen on approval
    ("clips", "approved_at", "REAL"),
    ("clips", "export_path", "TEXT"),        # zip of the export pack
    ("clips", "version", "INTEGER DEFAULT 1"),  # bumps on every quick-fix re-render
    ("hooks_used", "clip_id", "INTEGER"),
    ("posts", "platform", "TEXT"),
    ("posts", "created_at", "REAL"),
    ("clips", "critic", "TEXT"),             # JSON: AI critic scores, summary, attempts
    ("accounts", "pause_reason", "TEXT"),
    ("accounts", "warmup_until", "REAL"),     # new accounts post at most publish.warmup_cap per day until then
    ("posts", "scheduled_at", "REAL"),
    ("posts", "status", "TEXT DEFAULT 'posted'"),   # scheduled | held | posted | skipped
    ("posts", "error", "TEXT"),                     # why an automatic upload failed (post it by hand)
    ("posts", "likes", "INTEGER"),                  # stats you enter (or the APIs later)
    ("posts", "comments", "INTEGER"),
    ("posts", "shares", "INTEGER"),
    ("posts", "hold_3s", "REAL"),                   # % still watching after 3 s (TikTok / Reels)
    ("posts", "completion", "REAL"),                # % who watched to the end
    ("posts", "earnings", "REAL"),                  # campaign payout for this post, USD
    ("posts", "stats_at", "REAL"),
    ("posts", "external_id", "TEXT"),               # id on the platform (TikTok publish id, Instagram container)
    ("posts", "delivery", "TEXT"),                  # e.g. tiktok_drafts, instagram_processing
]


def connect(path: str | Path) -> sqlite3.Connection:
    """Opens (and creates if needed) the database.

    WAL mode + a busy timeout let the watcher and the dashboard (separate
    processes) read and write the same file at the same time."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row      # rows behave like dicts
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    for table, column, kind in MIGRATIONS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.commit()
    return conn


def loads(value, default=None):
    """Reads a JSON column (None-safe)."""
    if value in (None, ""):
        return default
    return json.loads(value)


def insert(conn: sqlite3.Connection, table: str, **values) -> int:
    """Inserts one row and returns its id. Dicts/lists are stored as JSON."""
    values = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in values.items()}
    values.setdefault("created_at", time.time())
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values()))
    conn.commit()
    return cur.lastrowid


def update(conn: sqlite3.Connection, table: str, row_id: int, **values) -> None:
    values = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in values.items()}
    sets = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*values.values(), row_id])
    conn.commit()


def spend_today_usd(conn: sqlite3.Connection) -> float:
    """Total AI spend since local midnight (for the daily cap)."""
    now = time.localtime()
    midnight = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM llm_usage WHERE created_at >= ?", (midnight,)
    ).fetchone()
    return float(row["total"])
