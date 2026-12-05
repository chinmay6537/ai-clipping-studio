"""TikTok drafts and Instagram Reels routes against fake APIs (no network)."""
import json
import time

import httpx
import pytest

from clipstudio.core import db as dbmod
from clipstudio.publish import instagram, tiktok

NOW = 1_800_000_000.0


def make_post(cfg, tmp_path, platform, scheduled_at=NOW - 60, language="en"):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    video = tmp_path / f"{platform}.mp4"
    video.write_bytes(b"\x00" * 4096)
    clip = dbmod.insert(conn, "clips", status="approved", language=language, path=str(video),
                        metadata={"texts": {platform: {"text": "Caption #GTA6"}}})
    post = dbmod.insert(conn, "posts", clip_id=clip, platform=platform, status="scheduled", scheduled_at=scheduled_at)
    return conn, clip, post


# ---- TikTok ---------------------------------------------------------------------------
class FakeTikTok:
    def __init__(self, refuse=False):
        self.calls, self.refuse = [], refuse

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.url.path == "/v2/oauth/token/":
            return httpx.Response(200, json={"access_token": "act.new", "refresh_token": "rft", "open_id": "u1",
                                             "expires_in": 86400})
        if request.url.path == "/v2/post/publish/inbox/video/init/":
            if self.refuse:
                return httpx.Response(403, json={"error": {"code": "scope_not_authorized", "message": "no video.upload"}})
            return httpx.Response(200, json={"data": {"publish_id": "p_123", "upload_url": "https://upload.tiktok.test/u/1"},
                                             "error": {"code": "ok"}})
        if request.url.host == "upload.tiktok.test":
            return httpx.Response(201)
        return httpx.Response(404)


@pytest.fixture
def tiktok_app(monkeypatch, cfg):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "key")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "secret")
    monkeypatch.setenv("TIKTOK_REDIRECT_URI", "https://example.test/callback")
    cfg.data["publish"]["tiktok"]["mode"] = "drafts"
    return cfg


def test_tiktok_login_from_pasted_link(tiktok_app):
    cfg = tiktok_app
    http = httpx.Client(transport=httpx.MockTransport(FakeTikTok().handler))
    assert "scope=video.upload" in tiktok.authorize_url("s1")
    with pytest.raises(tiktok.TikTokError, match="does not belong"):
        tiktok.exchange_code(cfg, "en", "https://example.test/callback?code=abc&state=other", "s1", http)
    tiktok.exchange_code(cfg, "en", "https://example.test/callback?code=abc&state=s1", "s1", http)
    saved = json.loads(tiktok.token_path(cfg, "en").read_text())
    assert saved["access_token"] == "act.new" and saved["expires_at"] > time.time()


def test_due_tiktok_post_goes_to_drafts(tiktok_app, tmp_path):
    cfg = tiktok_app
    tiktok._save(cfg, "en", {"access_token": "act.1", "refresh_token": "r", "expires_in": 86400})
    conn, _, post = make_post(cfg, tmp_path, "tiktok")
    _, _, later = make_post(cfg, tmp_path, "tiktok", scheduled_at=NOW + 3600)
    fake = FakeTikTok()
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    assert tiktok.deliver_due(cfg, conn, http, log=lambda *_: None, now=NOW) == 1
    init = next(r for r in fake.calls if r.url.path.endswith("/init/"))
    assert init.headers["Authorization"] == "Bearer act.1"
    assert json.loads(init.content)["source_info"] == {"source": "FILE_UPLOAD", "video_size": 4096,
                                                       "chunk_size": 4096, "total_chunk_count": 1}
    put = next(r for r in fake.calls if r.method == "PUT")
    assert put.headers["Content-Range"] == "bytes 0-4095/4096"
    row = conn.execute("SELECT status, delivery, external_id FROM posts WHERE id = ?", (post,)).fetchone()
    assert tuple(row) == ("scheduled", "tiktok_drafts", "p_123")           # stays queued until you post it
    assert conn.execute("SELECT delivery FROM posts WHERE id = ?", (later,)).fetchone()[0] is None
    assert tiktok.deliver_due(cfg, conn, http, log=lambda *_: None, now=NOW) == 0     # never twice


def test_tiktok_refusal_keeps_the_export_pack_route(tiktok_app, tmp_path):
    cfg = tiktok_app
    tiktok._save(cfg, "en", {"access_token": "act.1", "refresh_token": "r", "expires_in": 86400})
    conn, _, post = make_post(cfg, tmp_path, "tiktok")
    http = httpx.Client(transport=httpx.MockTransport(FakeTikTok(refuse=True).handler))
    assert tiktok.deliver_due(cfg, conn, http, log=lambda *_: None, now=NOW) == 0
    assert "no video.upload" in conn.execute("SELECT error FROM posts WHERE id = ?", (post,)).fetchone()[0]


def test_expired_tiktok_token_is_refreshed(tiktok_app):
    cfg = tiktok_app
    tiktok._save(cfg, "en", {"access_token": "old", "refresh_token": "r", "expires_in": 0})
    http = httpx.Client(transport=httpx.MockTransport(FakeTikTok().handler))
    assert tiktok.access_token(cfg, "en", http) == "act.new"


# ---- Instagram ---------------------------------------------------------------------------
class FakeInstagram:
    def __init__(self, statuses=("IN_PROGRESS", "FINISHED")):
        self.calls, self.statuses = [], list(statuses)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if request.url.host == "rupload.facebook.com":
            return httpx.Response(200, json={"success": True})
        if path.endswith("/media") and request.method == "POST":
            return httpx.Response(200, json={"id": "container_9"})
        if path.endswith("/container_9"):
            return httpx.Response(200, json={"status_code": self.statuses.pop(0)})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "media_77"})
        if path.endswith("/media_77"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/abc/"})
        return httpx.Response(404, json={"error": {"message": "unknown"}})


@pytest.fixture
def instagram_app(monkeypatch, cfg):
    monkeypatch.setenv("INSTAGRAM_TOKEN_EN", "igtoken")
    monkeypatch.setenv("INSTAGRAM_USER_ID_EN", "1789")
    cfg.data["publish"]["instagram"]["mode"] = "api"
    return cfg


def test_instagram_reel_upload_processing_and_publish(instagram_app, tmp_path):
    cfg = instagram_app
    conn, clip, post = make_post(cfg, tmp_path, "instagram")
    fake = FakeInstagram()
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    quiet = lambda *_: None                                                  # noqa: E731
    assert instagram.publish_due(cfg, conn, http, quiet, now=NOW) == 0       # pass 1: container + upload
    create = fake.calls[0].content.decode()
    assert "media_type=REELS" in create and "upload_type=resumable" in create
    upload = fake.calls[1]
    assert upload.headers["Authorization"] == "OAuth igtoken" and upload.headers["file_size"] == "4096"
    assert instagram.publish_due(cfg, conn, http, quiet, now=NOW) == 0       # pass 2: still processing
    assert instagram.publish_due(cfg, conn, http, quiet, now=NOW) == 1       # pass 3: finished -> published
    row = conn.execute("SELECT status, url FROM posts WHERE id = ?", (post,)).fetchone()
    assert tuple(row) == ("posted", "https://www.instagram.com/reel/abc/")
    assert conn.execute("SELECT status FROM clips WHERE id = ?", (clip,)).fetchone()[0] == "posted"


def test_instagram_processing_error_falls_back_to_manual(instagram_app, tmp_path):
    cfg = instagram_app
    conn, _, post = make_post(cfg, tmp_path, "instagram")
    http = httpx.Client(transport=httpx.MockTransport(FakeInstagram(statuses=["ERROR"]).handler))
    instagram.publish_due(cfg, conn, http, lambda *_: None, now=NOW)
    instagram.publish_due(cfg, conn, http, lambda *_: None, now=NOW)
    row = conn.execute("SELECT status, error FROM posts WHERE id = ?", (post,)).fetchone()
    assert row["status"] == "scheduled" and "could not process" in row["error"]


def test_routes_are_off_by_default(cfg, tmp_path):
    conn, _, _ = make_post(cfg, tmp_path, "tiktok")
    assert tiktok.deliver_due(cfg, conn) == 0 and instagram.publish_due(cfg, conn) == 0
