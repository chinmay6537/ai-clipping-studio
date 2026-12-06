"""Review dashboard API tests (FastAPI TestClient, no real server)."""
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipstudio.campaigns import briefs
from clipstudio.core import db as dbmod
from clipstudio.dashboard.app import create_app, get_token
from clipstudio.pipeline import Context, process_video
from tests.sample import make_sample


@pytest.fixture
def studio(cfg, tmp_path):
    cfg.data["paths"]["export"] = str(tmp_path / "export")
    cfg.data["paths"]["health"] = str(tmp_path / "health.json")
    sample = make_sample(tmp_path / "sample")
    clips = process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                          channel="teststreamer", platform="twitch", log=lambda *_: None)
    app = create_app(cfg, context_factory=lambda: Context.create(cfg, log=lambda *_: None), start_jobs=False)
    client = TestClient(app)
    client.headers["x-token"] = get_token(cfg)
    return client, clips[0]["clip_id"], cfg, sample


def wait_render(client, clip_id, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        clip = client.get(f"/api/clips/{clip_id}").json()
        if clip["status"] != "rendering":
            return clip
        time.sleep(0.5)
    raise AssertionError("re-render did not finish")


def test_token_is_required(studio):
    client, clip_id, cfg, _ = studio
    anonymous = TestClient(client.app)
    assert anonymous.get("/api/summary").status_code == 401
    assert anonymous.get("/").status_code == 401
    ok = anonymous.get(f"/?token={get_token(cfg)}")
    assert ok.status_code == 200 and "cs_token" in ok.cookies                # cookie remembers the phone
    assert anonymous.get("/api/summary").status_code == 200


def test_review_list_and_video_streaming(studio):
    client, clip_id, _, _ = studio
    clips = client.get("/api/clips?status=review").json()
    assert [c["id"] for c in clips] == [clip_id]
    clip = clips[0]
    assert clip["channel"] == "teststreamer" and len(clip["hooks"]) == 3 and clip["can_fix"]
    part = client.get(f"/api/clips/{clip_id}/video", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100              # phones need range requests
    summary = client.get("/api/summary").json()
    assert summary["counts"]["review"] == 1 and summary["watcher_running"] is False


def test_approve_builds_export_pack(studio):
    client, clip_id, _, _ = studio
    res = client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["youtube", "tiktok"]})
    assert res.status_code == 200, res.text
    assert set(res.json()["texts"]) == {"youtube", "tiktok"}
    assert {p["platform"] for p in res.json()["scheduled"]} == {"youtube", "tiktok"}      # the scheduler gave slots
    clip = client.get(f"/api/clips/{clip_id}").json()
    assert clip["status"] == "approved" and clip["has_export"] and clip["platforms"] == ["youtube", "tiktok"]
    zipped = client.get(f"/api/clips/{clip_id}/export")
    assert zipped.status_code == 200
    zip_path = Path(dbmod.connect(studio[2].path("paths.database", "")).execute(
        "SELECT export_path FROM clips").fetchone()[0])
    assert any(n.endswith(".mp4") for n in zipfile.ZipFile(zip_path).namelist())
    assert client.get("/api/summary").json()["approved_today"] == {"en": 1}
    assert client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["x"]}).status_code == 400   # only once

    queue = client.get("/api/posts?status=queue").json()
    assert len(queue) == 2 and all(p["text"]["text"] for p in queue)                    # captions ready to copy
    tiktok = next(p for p in queue if p["platform"] == "tiktok")
    assert client.post(f"/api/posts/{tiktok['id']}/posted", json={"url": "not a link"}).status_code == 400
    assert client.post(f"/api/posts/{tiktok['id']}/posted", json={"url": "https://tiktok.com/@me/video/1"}).status_code == 200
    youtube = next(p for p in queue if p["platform"] == "youtube")
    assert client.post(f"/api/posts/{youtube['id']}/skip").status_code == 200
    assert client.get(f"/api/clips/{clip_id}").json()["status"] == "posted"            # nothing left waiting
    assert client.get("/api/posts?status=queue").json() == []
    assert len(client.get("/api/posts?status=done").json()) == 2


def test_campaign_rules_block_a_wrong_platform(studio):
    client, clip_id, cfg, _ = studio
    conn = dbmod.connect(cfg.path("paths.database", ""))
    cid = briefs.create(conn, briefs.Campaign(name="Launch", streamers=["teststreamer"], required_tags=["#BrandGTA"],
                                              allowed_platforms=["tiktok"]))
    dbmod.update(conn, "clips", clip_id, campaign_id=cid)
    blocked = client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["instagram"]})
    assert blocked.status_code == 400 and "does not allow instagram" in blocked.json()["error"]
    ok = client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["tiktok"]})
    assert ok.status_code == 200 and "#BrandGTA" in ok.json()["texts"]["tiktok"]["text"]


def test_reject_frees_the_hook(studio):
    client, clip_id, cfg, _ = studio
    conn = dbmod.connect(cfg.path("paths.database", ""))
    assert conn.execute("SELECT COUNT(*) FROM hooks_used WHERE clip_id = ?", (clip_id,)).fetchone()[0] == 1
    assert client.post(f"/api/clips/{clip_id}/reject", json={"reason": "boring / no payoff"}).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM hooks_used WHERE clip_id = ?", (clip_id,)).fetchone()[0] == 0
    assert client.get("/api/clips?status=rejected").json()[0]["reject_reason"] == "boring / no payoff"


def test_quick_fix_swaps_hook_turns_voice_off_and_trims(studio):
    client, clip_id, _, _ = studio
    before = client.get(f"/api/clips/{clip_id}").json()
    res = client.post(f"/api/clips/{clip_id}/fix", json={"hook_index": 1, "voice": False, "trim_end": 2})
    assert res.status_code == 200
    after = wait_render(client, clip_id)
    assert after["error"] == "", after["error"]
    assert after["hook"] == before["hooks"][1]["text"] and after["hook_index"] == 1
    assert after["voice"] is False and after["version"] == before["version"] + 1
    assert after["duration"] == pytest.approx(before["duration"] - 2, abs=0.6)
    assert client.get(f"/api/clips/{clip_id}/video").status_code == 200       # new file is served
    # Voice off makes the originality checklist fail (own-channel clips need a voice line).
    assert "voice_present" in after["qa_failed"] and after["status"] == "failed_qa"

    impossible = client.post(f"/api/clips/{clip_id}/fix", json={"trim_start": 500})
    assert impossible.status_code == 200
    failed = wait_render(client, clip_id)
    assert "less than" in failed["error"] and failed["status"] == "failed_qa"


def test_add_link_and_campaign_forms(studio):
    client, _, cfg, _ = studio
    res = client.post("/api/inputs", json={"url": "https://www.twitch.tv/videos/123", "language": "hinglish",
                                           "start": "1:00:00", "end": "1:30:00"})
    assert res.status_code == 200 and res.json()["kind"] == "vod"
    row = dbmod.connect(cfg.path("paths.database", "")).execute("SELECT * FROM inputs").fetchone()
    assert (row["start"], row["end"], row["language"]) == (3600, 5400, "hinglish")
    assert client.post("/api/inputs", json={"url": "https://twitch.tv/x", "start": "soon"}).status_code == 400
    assert client.get("/api/health").json()["inputs"][0]["url"] == "https://www.twitch.tv/videos/123"

    assert client.post("/api/campaigns", json={"name": " "}).status_code == 400
    ok = client.post("/api/campaigns", json={"name": "Launch", "streamers": ["A"], "allowed_platforms": ["tiktok", "myspace"]})
    assert ok.status_code == 200
    saved = client.get("/api/campaigns").json()[0]
    assert saved["streamers"] == ["a"] and saved["allowed_platforms"] == ["tiktok"]


def test_dropped_clips_can_be_restored_but_blocked_ones_cannot(studio):
    client, clip_id, cfg, _ = studio
    conn = dbmod.connect(cfg.path("paths.database", ""))
    dbmod.update(conn, "clips", clip_id, status="dropped", reject_reason="critic 5.0/10: slow start",
                 critic={"overall": 5.0, "attempts": [{"scores": {"pacing": 4}, "summary": "slow start"}]})
    listed = client.get("/api/clips?status=dropped").json()
    assert listed[0]["critic"]["overall"] == 5.0 and listed[0]["critic"]["summary"] == "slow start"
    assert client.post(f"/api/clips/{clip_id}/restore").status_code == 200
    assert client.get(f"/api/clips/{clip_id}").json()["status"] == "review"
    dbmod.update(conn, "clips", clip_id, status="blocked")
    assert client.post(f"/api/clips/{clip_id}/restore").status_code == 400
    assert client.get("/api/summary").json()["disk_free_gb"] > 0


def test_accounts_and_pausing_through_the_api(studio):
    client, clip_id, _, _ = studio
    assert client.post("/api/accounts", json={"platform": "tiktok", "language": "en", "handle": "@myclips"}).status_code == 200
    assert client.post("/api/accounts", json={"platform": "tiktok", "language": "en", "handle": "other"}).status_code == 400
    account = client.get("/api/accounts").json()[0]
    assert account["handle"] == "myclips" and account["warming_up"] and account["daily_cap"] == 1
    assert client.post(f"/api/accounts/{account['id']}/pause", json={"reason": "TikTok warning"}).status_code == 200
    blocked = client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["tiktok"]})
    assert blocked.status_code == 400 and "paused" in blocked.json()["error"]
    assert client.get("/api/summary").json()["paused_accounts"] == 1
    assert client.post(f"/api/accounts/{account['id']}/resume").status_code == 200
    ok = client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["tiktok"]})
    assert ok.status_code == 200 and ok.json()["scheduled"][0]["account"] == "myclips"


def test_stats_entry_and_insights(studio):
    client, clip_id, _, _ = studio
    client.post(f"/api/clips/{clip_id}/approve", json={"platforms": ["tiktok"]})
    post_id = client.get("/api/posts?status=queue").json()[0]["id"]
    client.post(f"/api/posts/{post_id}/posted", json={"url": "https://tiktok.com/@me/video/1"})
    listed = client.get("/api/stats/posts").json()
    assert [p["id"] for p in listed] == [post_id] and listed[0]["views"] is None
    assert client.post(f"/api/stats/posts/{post_id}", json={"hold_3s": 140}).status_code == 400
    assert client.post(f"/api/stats/posts/{post_id}", json={"views": -5}).status_code == 400
    ok = client.post(f"/api/stats/posts/{post_id}", json={"views": 12000, "hold_3s": 72.5, "completion": 41})
    assert ok.status_code == 200
    data = client.get("/api/insights").json()
    assert data["report"]["total_views"] == 12000 and data["report"]["avg_retention"] == 56.8
    assert client.post("/api/insights/apply").status_code == 400                  # one post is not enough to learn


def test_quick_fix_can_switch_caption_style(studio):
    client, clip_id, _, _ = studio
    before = client.get(f"/api/clips/{clip_id}").json()
    assert before["style"] == "bold" and "condensed" in client.get("/api/summary").json()["styles"]
    client.post(f"/api/clips/{clip_id}/fix", json={"style": "condensed"})
    after = wait_render(client, clip_id)
    assert after["style"] == "condensed" and after["error"] == ""
    client.post(f"/api/clips/{clip_id}/fix", json={"style": "comic-sans"})
    assert "unknown caption style" in wait_render(client, clip_id)["error"]
