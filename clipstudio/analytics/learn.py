"""Learning loop: turns your results into small, explained config changes.

It only ever nudges a few settings, and only with enough data:
  - hook archetype weights per language (archetypes that retain better get
    picked more often; weak ones less)
  - detect.min_virality from your approval rate (too many rejects -> pickier;
    almost everything approved -> a little looser, so you get more clips)
  - story.max_seconds when shorter clips clearly retain better
  - watchlist suggestions: streamers whose clips you approve and that retain well

Changes are written to data/learned.yaml (with the reason for each) and
applied on top of config.yaml the next time the studio starts. Delete that
file to undo everything.
"""
from __future__ import annotations

import statistics
import time
from pathlib import Path

import yaml

from ..core.config import Config
from .report import build_report, group, post_rows

MIN_POSTS_PER_ARCHETYPE = 3
MIN_REVIEWED = 20


def learned_path(cfg: Config) -> Path:
    return cfg.path("learning.file", "data/learned.yaml")


def suggest(cfg: Config, conn) -> list[dict]:
    """Each suggestion: {"key", "value", "reason"} (key None = advice only)."""
    out: list[dict] = []
    rows = post_rows(conn, int(cfg.get("learning.days", 30)))

    # 1. Hook archetype weights, per language.
    for language in ("en", "hinglish"):
        stats = [g for g in group([r for r in rows if r["language"] == language], "archetype",
                                  MIN_POSTS_PER_ARCHETYPE) if g["retention"] is not None and g["key"] != "unknown"]
        if len(stats) < 2:
            continue
        mean = statistics.fmean(g["retention"] for g in stats)
        weights = {}
        for g in stats:
            w = 1 + 1.5 * (g["retention"] - mean) / mean if mean else 1.0
            weights[g["key"]] = round(min(1.6, max(0.6, w)), 2)
        best = max(stats, key=lambda g: g["retention"])
        out.append({"key": f"hooks.archetype_weights.{language}", "value": weights,
                    "reason": f"{language}: '{best['key']}' hooks retain best ({best['retention']} vs average "
                              f"{round(mean, 1)}) over {sum(g['posts'] for g in stats)} posts"})

    # 2. Pickiness from your approval rate.
    approval = build_report(conn, int(cfg.get("learning.days", 30)))["approval"]
    reviewed = approval["approved"] + approval["rejected"]
    current = float(cfg.get("detect.min_virality", 60))
    if reviewed >= MIN_REVIEWED and approval["approval_rate"] is not None:
        rate = approval["approval_rate"]
        if rate < 35 and current < 85:
            out.append({"key": "detect.min_virality", "value": min(85, current + 5),
                        "reason": f"you approved only {rate}% of {reviewed} clips - be pickier"})
        elif rate > 80 and current > 50:
            out.append({"key": "detect.min_virality", "value": max(50, current - 5),
                        "reason": f"you approved {rate}% of {reviewed} clips - allow a few more through"})

    # 3. Clip length.
    lengths = {g["key"]: g for g in group(rows, "length", 5) if g["retention"] is not None}
    short = [lengths[k] for k in ("under 20s", "under 30s") if k in lengths]
    long_ = [lengths[k] for k in ("under 45s", "45s+") if k in lengths]
    max_len = float(cfg.get("story.max_seconds", 45))
    if short and long_ and max_len > 25:
        s_ret = statistics.fmean(g["retention"] for g in short)
        l_ret = statistics.fmean(g["retention"] for g in long_)
        if s_ret > l_ret * 1.1:
            out.append({"key": "story.max_seconds", "value": max(25, max_len - 5),
                        "reason": f"clips under 30s retain {round(s_ret, 1)} vs {round(l_ret, 1)} for longer ones"})

    # 4. Streamers worth watching first (advice; you decide).
    watchlist = {c.lower() for c in cfg.get("watch.watchlist", []) or []}
    rates = {s["streamer"]: s for s in approval["by_streamer"]}
    for g in group(rows, "streamer", 3)[:3]:
        name = g["key"]
        if name.lower() in watchlist or name == "unknown":
            continue
        rate = rates.get(name, {}).get("approval_rate")
        if g["retention"] is not None and (rate is None or rate >= 50):
            out.append({"key": None, "value": name,
                        "reason": f"add '{name}' to watch.watchlist: retention {g['retention']} over {g['posts']} posts"
                                  + (f", you approve {rate}% of their clips" if rate is not None else "")})
    return out


def apply(cfg: Config, suggestions: list[dict]) -> Path:
    """Writes the config changes (not the advice) to data/learned.yaml."""
    path = learned_path(cfg)
    data = yaml.safe_load(path.read_text()) if path.exists() else {}
    data = data or {}
    notes = data.pop("_why", [])
    for s in suggestions:
        if not s["key"]:
            continue
        node = data
        keys = s["key"].split(".")
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = s["value"]
        notes.append(f"{time.strftime('%Y-%m-%d')}: {s['key']} -> {s['value']} ({s['reason']})")
    data["_why"] = notes[-50:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Learned from your results by `python -m clipstudio learn`.\n"
                    "# Applied on top of config.yaml at start-up. Delete this file to undo.\n"
                    + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return path
