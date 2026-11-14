"""Disk cleanup tests: old files go, anything a clip in review needs stays."""
import os
import time

from clipstudio.core import db as dbmod
from clipstudio.maintenance import cleanup

DAY = 86400


def make(path, age_days, size=1000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    old = time.time() - age_days * DAY
    os.utime(path, (old, old))
    return path


def test_cleanup_keeps_what_review_needs_and_deletes_the_rest(cfg, tmp_path):
    for key in ("windows", "vods", "clips", "export", "work", "buffers"):
        cfg.data["paths"][key] = str(tmp_path / key)
    conn = dbmod.connect(cfg.path("paths.database", ""))
    p = lambda key, name: tmp_path / key / name                                 # noqa: E731

    window_in_review = make(p("windows", "w_review.mp4"), 5)
    window_old = make(p("windows", "w_old.mp4"), 5)
    window_new = make(p("windows", "w_new.mp4"), 0.5)
    voice = make(p("work", "clip_00001/voice.mp3"), 5)
    review_render = make(p("clips", "clip_00001.mp4"), 5)
    rejected_render = make(p("clips", "clip_00002.mp4"), 5)
    approved_recent = make(p("clips", "clip_00003.mp4"), 5)
    orphan_new = make(p("clips", "clip_00009.mp4"), 1)
    vod_old = make(p("vods", "twitch_1/audio.m4a"), 5)
    export_old = make(p("export", "2026-10-01/clip_00004_en.zip"), 20)
    export_new = make(p("export", "2026-11-14/clip_00003_en.zip"), 1)
    stale_buffer = make(p("buffers", "twitch_x/s000/seg_00000.ts"), 0.2)
    rejected_work = make(p("work", "clip_00002/hook.png"), 2)

    dbmod.insert(conn, "clips", status="review", path=str(review_render),
                 plan={"source": str(window_in_review), "voice_path": str(voice)})
    dbmod.insert(conn, "clips", status="rejected", path=str(rejected_render), plan={"source": str(window_old)})
    dbmod.insert(conn, "clips", status="approved", path=str(approved_recent), plan={})

    preview = cleanup(cfg, conn, dry_run=True)
    assert window_old.exists() and preview["files"] > 0                         # dry run touches nothing

    report = cleanup(cfg, conn)
    for kept in (window_in_review, voice, review_render, window_new, approved_recent, orphan_new, export_new):
        assert kept.exists(), kept
    for gone in (window_old, rejected_render, vod_old, export_old, stale_buffer, rejected_work):
        assert not gone.exists(), gone
    assert report["files"] == 2 and report["folders"] == 4                      # 2 files + vod/export/buffer/work folders
    assert cleanup(cfg, conn)["files"] == 0                                      # nothing left to do


def test_cleanup_never_leaves_its_own_folders(cfg, tmp_path):
    cfg.data["paths"]["vods"] = str(tmp_path / "vods")
    outside = make(tmp_path / "precious" / "keep.mp4", 30)
    link_target = tmp_path / "vods" / "linked"
    link_target.parent.mkdir(parents=True, exist_ok=True)
    link_target.symlink_to(outside.parent, target_is_directory=True)
    cleanup(cfg, dbmod.connect(cfg.path("paths.database", "")))
    assert outside.exists()
