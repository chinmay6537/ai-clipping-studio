"""YouTube upload route tests with a stand-in for the Google API client."""
import time

import pytest

from clipstudio.core import db as dbmod
from clipstudio.publish import youtube

NOW = 1_800_000_000.0


class FakeYouTube:
    """Mimics service.videos().insert(...).next_chunk()."""

    def __init__(self, fail=False):
        self.bodies, self.fail = [], fail

    def videos(self):
        return self

    def insert(self, part, body, media_body):
        assert part == "snippet,status" and media_body.mimetype() == "video/mp4"
        self.bodies.append(body)
        return self

    def next_chunk(self):
        if self.fail:
            raise RuntimeError("quotaExceeded")
        return None, {"id": f"vid{len(self.bodies)}"}


@pytest.fixture
def studio(cfg, tmp_path):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * 2048)
    clip_id = dbmod.insert(conn, "clips", status="approved", language="en", path=str(video),
                           plan={"voice_path": "voice.mp3"},
                           metadata={"hashtags": ["GTA6", "gaming"],
                                     "texts": {"youtube": {"title": "He had <ONE> job #Shorts",
                                                           "text": "Caption\n\nVoiceover is AI-generated."}}})
    post_id = dbmod.insert(conn, "posts", clip_id=clip_id, platform="youtube", status="scheduled",
                           scheduled_at=NOW + 3 * 3600)
    return conn, clip_id, post_id


def test_body_schedules_private_and_declares_ai_voice():
    body = youtube.video_body("Title <x>", "desc", ["GTA6"] * 200, "hinglish", NOW + 7200, True, NOW)
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == youtube.rfc3339(NOW + 7200)
    assert body["status"]["containsSyntheticMedia"] is True and body["status"]["selfDeclaredMadeForKids"] is False
    assert body["snippet"]["title"] == "Title x" and body["snippet"]["categoryId"] == "20"
    assert body["snippet"]["defaultLanguage"] == "hi"
    assert sum(len(t) + 1 for t in body["snippet"]["tags"]) <= 500
    now_body = youtube.video_body("t", "d", [], "en", NOW - 10, False, NOW)
    assert now_body["status"] == {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": False,
                                  "privacyStatus": "public"}


def test_export_mode_never_uploads(cfg, studio):
    conn, _, _ = studio
    fake = FakeYouTube()
    assert youtube.publish_pending(cfg, conn, lambda lang: fake, log=lambda *_: None, now=NOW) == 0
    assert fake.bodies == []


def test_unaudited_project_is_refused(cfg, studio):
    conn, _, _ = studio
    cfg.data["publish"]["youtube"].update(mode="api", audited=False)
    messages, fake = [], FakeYouTube()
    assert youtube.publish_pending(cfg, conn, lambda lang: fake, log=messages.append, now=NOW) == 0
    assert fake.bodies == [] and "locked private" in messages[0]


def test_audited_upload_schedules_on_youtube_and_marks_posted(cfg, studio):
    conn, clip_id, post_id = studio
    cfg.data["publish"]["youtube"].update(mode="api", audited=True)
    fake = FakeYouTube()
    assert youtube.publish_pending(cfg, conn, lambda lang: fake, log=lambda *_: None, now=NOW) == 1
    body = fake.bodies[0]
    assert body["status"]["publishAt"] == youtube.rfc3339(NOW + 3 * 3600)
    assert body["status"]["containsSyntheticMedia"] is True
    assert "<" not in body["snippet"]["title"] and "AI-generated" in body["snippet"]["description"]
    post = conn.execute("SELECT status, url, posted_at FROM posts WHERE id = ?", (post_id,)).fetchone()
    assert post["status"] == "posted" and post["url"] == "https://youtube.com/shorts/vid1"
    assert post["posted_at"] == NOW + 3 * 3600
    assert conn.execute("SELECT status FROM clips WHERE id = ?", (clip_id,)).fetchone()[0] == "posted"
    assert youtube.publish_pending(cfg, conn, lambda lang: fake, log=lambda *_: None, now=NOW) == 0   # once only


def test_failed_upload_stays_in_the_queue_for_manual_posting(cfg, studio):
    conn, _, post_id = studio
    cfg.data["publish"]["youtube"].update(mode="api", audited=True)
    assert youtube.publish_pending(cfg, conn, lambda lang: FakeYouTube(fail=True), log=lambda *_: None, now=NOW) == 0
    post = conn.execute("SELECT status, error FROM posts WHERE id = ?", (post_id,)).fetchone()
    assert post["status"] == "scheduled" and "quotaExceeded" in post["error"]
    calls = FakeYouTube()
    youtube.publish_pending(cfg, conn, lambda lang: calls, log=lambda *_: None, now=NOW)
    assert calls.bodies == []                                     # no retry loop against the quota


def test_missing_login_explains_what_to_do(cfg):
    with pytest.raises(youtube.YouTubeError, match="youtube-login --language en"):
        youtube.service_for(cfg, "en")
