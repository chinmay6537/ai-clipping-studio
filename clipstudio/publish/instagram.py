"""Instagram Reels route (Instagram Graph API, resumable upload).

Off by default (`publish.instagram.mode: export`). Needs an Instagram
professional (Business/Creator) account linked to a Facebook Page, a Meta
app with `instagram_content_publish` approved, and a long-lived access
token + the Instagram user id per account set in .env:
  INSTAGRAM_TOKEN_EN / INSTAGRAM_USER_ID_EN, INSTAGRAM_TOKEN_HINGLISH / INSTAGRAM_USER_ID_HINGLISH

Flow, run by the watcher every minute when a Reel is due (Instagram has no
scheduled publishing in the API, so the studio publishes at the slot):
  1. POST graph.facebook.com/<ver>/<ig_id>/media  media_type=REELS, upload_type=resumable, caption
  2. POST rupload.facebook.com/ig-api-upload/<ver>/<container>  the video bytes
  3. GET  /<container>?fields=status_code   until FINISHED (checked on later passes)
  4. POST /<ig_id>/media_publish  creation_id=<container>
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import httpx

from ..core import db as dbmod
from ..core.config import Config

GRAPH = "https://graph.facebook.com"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"


class InstagramError(RuntimeError):
    pass


def enabled(cfg: Config) -> bool:
    return cfg.get("publish.instagram.mode", "export") == "api"


def credentials(language: str) -> tuple[str, str]:
    suffix = language.upper()
    token, user = os.environ.get(f"INSTAGRAM_TOKEN_{suffix}", ""), os.environ.get(f"INSTAGRAM_USER_ID_{suffix}", "")
    if not (token and user):
        raise InstagramError(f"set INSTAGRAM_TOKEN_{suffix} and INSTAGRAM_USER_ID_{suffix} in .env")
    return token, user


def _check(resp: httpx.Response, what: str) -> dict:
    data = resp.json() if resp.content else {}
    if resp.status_code != 200 or "error" in data:
        message = (data.get("error") or {}).get("message") if isinstance(data, dict) else None
        raise InstagramError(f"{what} failed: {message or resp.status_code}")
    return data


def start_upload(http: httpx.Client, version: str, token: str, ig_id: str, video_path: str, caption: str) -> str:
    """Creates the Reel container and uploads the video. Returns the container id."""
    container = _check(http.post(f"{GRAPH}/{version}/{ig_id}/media", data={
        "media_type": "REELS", "upload_type": "resumable", "caption": caption[:2200], "access_token": token}),
        "creating the Reel")["id"]
    size = Path(video_path).stat().st_size
    with open(video_path, "rb") as f:
        _check(http.post(f"{RUPLOAD}/{version}/{container}", content=f.read(), headers={
            "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)}), "uploading the video")
    return container


def container_status(http: httpx.Client, version: str, token: str, container: str) -> str:
    return _check(http.get(f"{GRAPH}/{version}/{container}", params={"fields": "status_code", "access_token": token}),
                  "checking the upload")["status_code"]


def publish(http: httpx.Client, version: str, token: str, ig_id: str, container: str) -> str:
    """Publishes the processed container; returns the post's permalink (or media id)."""
    media_id = _check(http.post(f"{GRAPH}/{version}/{ig_id}/media_publish",
                                data={"creation_id": container, "access_token": token}), "publishing")["id"]
    try:
        return _check(http.get(f"{GRAPH}/{version}/{media_id}", params={"fields": "permalink", "access_token": token}),
                      "reading the link").get("permalink") or media_id
    except InstagramError:
        return media_id


def publish_due(cfg: Config, conn: sqlite3.Connection, http: httpx.Client | None = None, log=print,
                now: float | None = None) -> int:
    """Advances every due Instagram post one step (upload -> processing -> published).
    Returns how many were published on this pass."""
    if not enabled(cfg):
        return 0
    now = time.time() if now is None else now
    version = cfg.get("publish.instagram.api_version", "v27.0")
    http = http or httpx.Client(timeout=180)
    rows = conn.execute(
        "SELECT p.*, c.path, c.language, c.metadata FROM posts p JOIN clips c ON c.id = p.clip_id "
        "WHERE p.platform = 'instagram' AND p.status = 'scheduled' AND p.scheduled_at <= ? AND p.error IS NULL "
        "ORDER BY p.scheduled_at", (now,)).fetchall()
    published = 0
    for row in rows:
        try:
            token, ig_id = credentials(row["language"])
            if not row["external_id"]:
                text = ((dbmod.loads(row["metadata"], {}) or {}).get("texts", {}) or {}).get("instagram", {})
                container = start_upload(http, version, token, ig_id, row["path"], text.get("text", ""))
                dbmod.update(conn, "posts", row["id"], external_id=container, delivery="instagram_processing")
                log(f"instagram: clip {row['clip_id']} uploaded, waiting for Instagram to process it")
                continue
            status = container_status(http, version, token, row["external_id"])
            if status == "IN_PROGRESS":
                continue
            if status != "FINISHED":
                raise InstagramError(f"Instagram could not process the video ({status})")
            link = publish(http, version, token, ig_id, row["external_id"])
            dbmod.update(conn, "posts", row["id"], status="posted", posted_at=now, delivery="instagram_published",
                         url=link if str(link).startswith("http") else f"https://www.instagram.com/ (media {link})")
            from .scheduler import finish_clip_if_done
            finish_clip_if_done(conn, row["clip_id"])
            log(f"instagram: clip {row['clip_id']} is live")
            published += 1
        except (InstagramError, httpx.HTTPError, OSError) as e:
            dbmod.update(conn, "posts", row["id"], error=f"Instagram publishing failed: {e}"[:300])
            log(f"instagram: post {row['id']} not published ({e}) - post it by hand from the Post queue")
    return published
