"""TikTok "send to drafts" route (Content Posting API, inbox upload).

The brief's preferred TikTok flow: when a TikTok post is due, the clip is
uploaded to your TikTok inbox as a draft. You get a TikTok notification,
add a trending sound in the app and post it yourself - native posting is
the safest route for the account and the only way to use trending sounds.

Off by default (`publish.tiktok.mode: export`). Needs a TikTok developer
app with the Content Posting API and the `video.upload` scope approved.
Login once per account set:  python -m clipstudio tiktok-login --language en

API (open.tiktokapis.com, v2):
  POST /v2/post/publish/inbox/video/init/   -> publish_id + upload_url
  PUT  <upload_url>                          the video bytes (one chunk for clips under 64 MB)
  POST /v2/post/publish/status/fetch/        processing status
  POST /v2/oauth/token/                      login + token refresh
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..core import db as dbmod
from ..core.config import Config

API = "https://open.tiktokapis.com"
AUTHORIZE = "https://www.tiktok.com/v2/auth/authorize/"
SINGLE_CHUNK_LIMIT = 64 * 1024 * 1024


class TikTokError(RuntimeError):
    pass


def enabled(cfg: Config) -> bool:
    return cfg.get("publish.tiktok.mode", "export") == "drafts"


def token_path(cfg: Config, language: str) -> Path:
    return cfg.path("paths.database", "data/studio.db").parent / "tiktok" / f"token_{language}.json"


def _app() -> tuple[str, str, str]:
    key, secret = os.environ.get("TIKTOK_CLIENT_KEY", ""), os.environ.get("TIKTOK_CLIENT_SECRET", "")
    redirect = os.environ.get("TIKTOK_REDIRECT_URI", "")
    if not (key and secret and redirect):
        raise TikTokError("set TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET and TIKTOK_REDIRECT_URI in .env")
    return key, secret, redirect


def authorize_url(state: str) -> str:
    key, _, redirect = _app()
    return AUTHORIZE + "?" + urlencode({"client_key": key, "scope": "video.upload", "response_type": "code",
                                        "redirect_uri": redirect, "state": state})


def _save(cfg: Config, language: str, data: dict) -> dict:
    token = {"access_token": data["access_token"], "refresh_token": data["refresh_token"],
             "open_id": data.get("open_id", ""), "expires_at": time.time() + float(data.get("expires_in", 86400)) - 300}
    path = token_path(cfg, language)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(token))
    path.chmod(0o600)                                 # the token can upload to your account: keep it private
    return token


def exchange_code(cfg: Config, language: str, redirected_url: str, state: str,
                  http: httpx.Client | None = None) -> dict:
    """Turns the page TikTok redirected you to (pasted URL) into a saved login."""
    query = parse_qs(urlparse(redirected_url.strip()).query)
    if query.get("state", [""])[0] != state:
        raise TikTokError("the pasted link does not belong to this login attempt - start again")
    if "code" not in query:
        raise TikTokError("no code in that link: " + query.get("error_description", ["login was cancelled"])[0])
    key, secret, redirect = _app()
    http = http or httpx.Client(timeout=30)
    resp = http.post(f"{API}/v2/oauth/token/", data={"client_key": key, "client_secret": secret,
                                                     "code": query["code"][0], "grant_type": "authorization_code",
                                                     "redirect_uri": redirect})
    data = resp.json()
    if "access_token" not in data:
        raise TikTokError(f"TikTok login failed: {data.get('error_description') or data}")
    return _save(cfg, language, data)


def login(cfg: Config, language: str) -> Path:
    """Interactive login: open the link, approve, paste back the page address."""
    state = secrets.token_urlsafe(12)
    print("1. Open this link and log in with your", language, "TikTok account:\n\n  ", authorize_url(state))
    print("\n2. After approving, your browser opens your redirect address (it may show an error page - fine).")
    pasted = input("3. Paste that full address here: ")
    exchange_code(cfg, language, pasted, state)
    return token_path(cfg, language)


def access_token(cfg: Config, language: str, http: httpx.Client) -> str:
    path = token_path(cfg, language)
    if not path.exists():
        raise TikTokError(f"no TikTok login for {language} - run: python -m clipstudio tiktok-login --language {language}")
    token = json.loads(path.read_text())
    if time.time() < token["expires_at"]:
        return token["access_token"]
    key, secret, _ = _app()
    resp = http.post(f"{API}/v2/oauth/token/", data={"client_key": key, "client_secret": secret,
                                                     "grant_type": "refresh_token",
                                                     "refresh_token": token["refresh_token"]})
    data = resp.json()
    if "access_token" not in data:
        raise TikTokError(f"the {language} TikTok login expired - run tiktok-login again")
    return _save(cfg, language, data)["access_token"]


def send_to_drafts(http: httpx.Client, token: str, video_path: str) -> str:
    """Uploads one video to the user's TikTok inbox. Returns the publish_id."""
    size = Path(video_path).stat().st_size
    if size > SINGLE_CHUNK_LIMIT:
        raise TikTokError("clip is over 64 MB - too big for a single-chunk upload")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"}
    init = http.post(f"{API}/v2/post/publish/inbox/video/init/", headers=headers, json={
        "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}})
    body = init.json()
    error = body.get("error", {})
    if init.status_code != 200 or error.get("code") not in (None, "ok"):
        raise TikTokError(f"TikTok refused the upload: {error.get('message') or body}")
    data = body["data"]
    with open(video_path, "rb") as f:
        put = http.put(data["upload_url"], content=f.read(), headers={
            "Content-Type": "video/mp4", "Content-Length": str(size), "Content-Range": f"bytes 0-{size - 1}/{size}"})
    if put.status_code not in (200, 201):
        raise TikTokError(f"video upload failed ({put.status_code})")
    return data["publish_id"]


def deliver_due(cfg: Config, conn: sqlite3.Connection, http: httpx.Client | None = None, log=print,
                now: float | None = None) -> int:
    """Sends due TikTok posts to your drafts. The post stays in the queue until
    you post it in the app and paste the link."""
    if not enabled(cfg):
        return 0
    now = time.time() if now is None else now
    http = http or httpx.Client(timeout=120)
    rows = conn.execute(
        "SELECT p.id, p.clip_id, c.path, c.language FROM posts p JOIN clips c ON c.id = p.clip_id "
        "WHERE p.platform = 'tiktok' AND p.status = 'scheduled' AND p.scheduled_at <= ? "
        "AND p.delivery IS NULL AND p.error IS NULL ORDER BY p.scheduled_at", (now,)).fetchall()
    sent = 0
    for row in rows:
        try:
            publish_id = send_to_drafts(http, access_token(cfg, row["language"], http), row["path"])
        except (TikTokError, httpx.HTTPError, OSError) as e:
            dbmod.update(conn, "posts", row["id"], error=f"TikTok drafts failed: {e}"[:300])
            log(f"tiktok: post {row['id']} not sent ({e}) - use the export pack instead")
            continue
        dbmod.update(conn, "posts", row["id"], delivery="tiktok_drafts", external_id=publish_id)
        log(f"tiktok: clip {row['clip_id']} is in your TikTok drafts - add a sound and post it")
        sent += 1
    return sent
