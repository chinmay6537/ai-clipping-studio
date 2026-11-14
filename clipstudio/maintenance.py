"""Disk cleanup. Video piles up fast; this deletes what is no longer needed.

Never deleted: anything a clip waiting for review still needs (its render,
the footage window and voice file a quick fix would re-render from), your
.env, the database, and anything outside the studio's own data folders.

Deleted after the ages set under `storage:` in config.yaml:
  - footage windows and VOD downloads no clip in review still needs
  - renders of rejected / dropped / blocked clips (and files no clip owns)
  - export packs (with the approved clip's render) after `keep_exports_days`
  - temporary render folders, and stream buffers left behind by a crash
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

from .core import db as dbmod
from .core.config import Config

ACTIVE = ("review", "rendering", "failed_qa")
DISCARDED = ("rejected", "dropped", "blocked")
DONE = ("approved", "posted")


def _age_days(path: Path, now: float) -> float:
    return (now - path.stat().st_mtime) / 86400


def _newest_mtime(folder: Path) -> float:
    times = [p.stat().st_mtime for p in folder.rglob("*") if p.is_file()]
    return max(times, default=folder.stat().st_mtime)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def cleanup(cfg: Config, conn: sqlite3.Connection, dry_run: bool = False, now: float | None = None) -> dict:
    """Returns {"files": n, "folders": n, "freed_mb": x, "items": [paths]}."""
    now = time.time() if now is None else now
    keep_windows = float(cfg.get("storage.keep_windows_days", 2))
    keep_discarded = float(cfg.get("storage.keep_discarded_days", 3))
    keep_exports = float(cfg.get("storage.keep_exports_days", 14))
    keep_vods = float(cfg.get("storage.keep_vod_days", 2))

    clips = conn.execute("SELECT id, status, path, plan, approved_at FROM clips").fetchall()
    protected: set[Path] = set()                  # everything an active clip may still need
    owned: dict[Path, str] = {}                   # render path -> clip status
    for c in clips:
        plan = dbmod.loads(c["plan"], {}) or {}
        if c["path"]:
            owned[Path(c["path"]).resolve()] = c["status"]
        if c["status"] in ACTIVE:
            for p in (c["path"], plan.get("source"), plan.get("voice_path")):
                if p:
                    protected.add(Path(p).resolve())

    report = {"files": 0, "folders": 0, "freed_mb": 0.0, "items": []}

    def remove_file(path: Path) -> None:
        if path.resolve() in protected or path.is_symlink():
            return
        report["files"] += 1
        report["freed_mb"] += path.stat().st_size / 1e6
        report["items"].append(str(path))
        if not dry_run:
            path.unlink(missing_ok=True)

    def remove_folder(folder: Path, root: Path) -> None:
        if folder.is_symlink() or not _inside(folder, root) or folder.resolve() == root.resolve():
            return
        if any(p.resolve() in protected for p in folder.rglob("*")):
            return
        size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
        report["folders"] += 1
        report["freed_mb"] += size / 1e6
        report["items"].append(str(folder) + "/")
        if not dry_run:
            shutil.rmtree(folder, ignore_errors=True)

    # Footage windows around live moments.
    windows = cfg.path("paths.windows", "data/windows")
    if windows.exists():
        for f in windows.glob("*.mp4"):
            if _age_days(f, now) >= keep_windows:
                remove_file(f)

    # VOD downloads: whole folder once nothing in it is needed and it is old enough.
    vods = cfg.path("paths.vods", "data/vods")
    if vods.exists():
        for folder in (p for p in vods.iterdir() if p.is_dir()):
            if (now - _newest_mtime(folder)) / 86400 >= keep_vods:
                remove_folder(folder, vods)

    # Rendered clips.
    clips_dir = cfg.path("paths.clips", "out/clips")
    if clips_dir.exists():
        for f in clips_dir.glob("*.mp4"):
            status = owned.get(f.resolve())
            age = _age_days(f, now)
            if status in DISCARDED or status is None:          # rejected/dropped/blocked, or no clip owns it
                if age >= keep_discarded:
                    remove_file(f)
            elif status in DONE and age >= keep_exports:       # the export pack held the copy you post
                remove_file(f)

    # Export packs, by day folder.
    exports = cfg.path("paths.export", "out/export")
    if exports.exists():
        for day in (p for p in exports.iterdir() if p.is_dir()):
            if (now - _newest_mtime(day)) / 86400 >= keep_exports:
                remove_folder(day, exports)

    # Temporary render folders of clips no longer waiting for review.
    work = cfg.path("paths.work", "data/work")
    active_ids = {c["id"] for c in clips if c["status"] in ACTIVE}
    if work.exists():
        for folder in (p for p in work.iterdir() if p.is_dir() and p.name.startswith("clip_")):
            try:
                clip_id = int(folder.name.split("_")[1])
            except (IndexError, ValueError):
                continue
            if clip_id not in active_ids and (now - _newest_mtime(folder)) / 86400 >= 1:
                remove_folder(folder, work)

    # Stream buffers left behind by a crash (a live recording writes every few seconds).
    buffers = cfg.path("paths.buffers", "data/buffers")
    if buffers.exists():
        for session in buffers.glob("*/s[0-9][0-9][0-9]"):
            if session.is_dir() and now - _newest_mtime(session) > 3600:
                remove_folder(session, buffers)

    report["freed_mb"] = round(report["freed_mb"], 1)
    return report


def disk_free_gb(cfg: Config) -> float:
    folder = cfg.path("paths.database", "data/studio.db").parent
    folder.mkdir(parents=True, exist_ok=True)
    return round(shutil.disk_usage(folder).free / 1e9, 1)
