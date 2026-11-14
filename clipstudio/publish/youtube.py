"""YouTube Shorts publishing through the official YouTube Data API.

Off by default (`publish.youtube.mode: export`). Turn it on only after your
Google Cloud project has passed YouTube's API audit: uploads from an
unaudited project are locked to private for good (they cannot be appealed),
which is why the studio refuses to upload while `audited` is false.

How it works once on:
  1. one-time login per account set:  python -m clipstudio youtube-login --language en
  2. when you approve a clip for YouTube, the scheduler picks a slot
  3. the clip is uploaded right away as private with `publishAt` = that slot,
     so YouTube itself publishes it on time (your laptop may be asleep)
  4. AI voice clips are uploaded with containsSyntheticMedia = true (the
     platform's own AI label), plus the disclosure line in the description

Uploading is the publishing step you approved in the dashboard / bot; it
never happens for a clip you did not approve.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from ..core import db as dbmod
from ..core.config import Config

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          # read-only: lets the studio pull views / retention of your own Shorts for the learning loop
          "https://www.googleapis.com/auth/yt-analytics.readonly",
          "https://www.googleapis.com/auth/youtube.readonly"]
GAMING_CATEGORY = "20"


class YouTubeError(RuntimeError):
    pass


def token_path(cfg: Config, language: str) -> Path:
    return cfg.path("paths.database", "data/studio.db").parent / "youtube" / f"token_{language}.json"


def client_secret_path(cfg: Config) -> Path:
    return cfg.path("publish.youtube.client_secret", "data/youtube/client_secret.json")


def login(cfg: Config, language: str) -> Path:
    """Opens Google's consent page in your browser and saves the token for
    this account set. Sign in with the Google account that owns the channel."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    secret = client_secret_path(cfg)
    if not secret.exists():
        raise YouTubeError(f"put your OAuth client file at {secret} first (see docs/SETUP.md)")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    out = token_path(cfg, language)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(creds.to_json())
    out.chmod(0o600)                                 # the token can upload to your channel: keep it private
    return out


def service_for(cfg: Config, language: str):
    """An authorised YouTube API client for this account set."""
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=credentials_for(cfg, language), cache_discovery=False)


def credentials_for(cfg: Config, language: str):
    """The saved Google login for this account set, refreshed if needed."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = token_path(cfg, language)
    if not path.exists():
        raise YouTubeError(f"no YouTube login for the {language} channel - run: "
                           f"python -m clipstudio youtube-login --language {language}")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            path.write_text(creds.to_json())
        else:
            raise YouTubeError(f"the {language} YouTube login expired - run youtube-login again")
    return creds


def rfc3339(unix: float) -> str:
    return datetime.fromtimestamp(unix, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def video_body(title: str, description: str, tags: list[str], language: str, publish_at: float | None,
               ai_voice: bool, now: float) -> dict:
    """The metadata YouTube receives. Scheduled clips go up private with
    publishAt; YouTube makes them public at that time."""
    clean = lambda s: s.replace("<", "").replace(">", "")      # noqa: E731  (YouTube forbids < and >)
    status = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": bool(ai_voice)}
    if publish_at and publish_at > now + 60:
        status.update(privacyStatus="private", publishAt=rfc3339(publish_at))
    else:
        status["privacyStatus"] = "public"
    tag_list, used = [], 0
    for t in tags:                                   # tags share a 500-character budget
        if used + len(t) + 1 > 480:
            break
        tag_list.append(t)
        used += len(t) + 1
    return {"snippet": {"title": clean(title)[:100], "description": clean(description).encode()[:4900].decode(
                "utf-8", "ignore"), "tags": tag_list, "categoryId": GAMING_CATEGORY,
                        "defaultLanguage": "hi" if language == "hinglish" else "en"},
            "status": status}


def upload(service, video_path: str, body: dict) -> str:
    """Resumable upload; returns the new video id."""
    from googleapiclient.http import MediaFileUpload

    request = service.videos().insert(part="snippet,status", body=body,
                                      media_body=MediaFileUpload(video_path, mimetype="video/mp4",
                                                                 chunksize=-1, resumable=True))
    response = None
    while response is None:
        _, response = request.next_chunk()
    if "id" not in response:
        raise YouTubeError(f"YouTube did not return a video id: {response}")
    return response["id"]


def enabled(cfg: Config) -> bool:
    return cfg.get("publish.youtube.mode", "export") == "api"


def publish_pending(cfg: Config, conn: sqlite3.Connection, service_factory=None, log=print,
                    now: float | None = None) -> int:
    """Uploads approved YouTube posts that have not been uploaded yet.
    Returns how many were uploaded."""
    if not enabled(cfg):
        return 0
    if not cfg.get("publish.youtube.audited", False):
        log("youtube: API mode is on but publish.youtube.audited is false - uploads from an unaudited "
            "project are locked private forever, so nothing was uploaded")
        return 0
    now = time.time() if now is None else now
    factory = service_factory or (lambda language: service_for(cfg, language))
    rows = conn.execute(
        "SELECT p.*, c.path, c.language, c.metadata, c.plan FROM posts p JOIN clips c ON c.id = p.clip_id "
        "WHERE p.platform = 'youtube' AND p.status = 'scheduled' AND p.url IS NULL AND p.error IS NULL "
        "ORDER BY p.scheduled_at").fetchall()
    uploaded = 0
    services: dict[str, object] = {}
    for row in rows:
        meta = dbmod.loads(row["metadata"], {}) or {}
        text = (meta.get("texts") or {}).get("youtube", {})
        plan = dbmod.loads(row["plan"], {}) or {}
        body = video_body(text.get("title") or meta.get("title", "GTA clip"), text.get("text", ""),
                          meta.get("hashtags", []), row["language"], row["scheduled_at"],
                          bool(plan.get("voice_path")) and cfg.get("publish.youtube.declare_ai_voice", True), now)
        try:
            if row["language"] not in services:
                services[row["language"]] = factory(row["language"])
            video_id = upload(services[row["language"]], row["path"], body)
        except Exception as e:                       # login missing, quota, network... keep the post for manual posting
            dbmod.update(conn, "posts", row["id"], error=f"YouTube upload failed: {e}"[:300])
            log(f"youtube: post {row['id']} not uploaded ({e}) - post it by hand from the Post queue")
            continue
        when = row["scheduled_at"] if body["status"].get("publishAt") else now
        dbmod.update(conn, "posts", row["id"], status="posted", url=f"https://youtube.com/shorts/{video_id}",
                     posted_at=when, error=None)
        from .scheduler import finish_clip_if_done
        finish_clip_if_done(conn, row["clip_id"])
        log(f"youtube: clip {row['clip_id']} uploaded, goes public {('at ' + body['status']['publishAt']) if body['status'].get('publishAt') else 'now'}")
        uploaded += 1
    return uploaded
