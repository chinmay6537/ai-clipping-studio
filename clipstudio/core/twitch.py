"""Minimal Twitch Helix API client (app access token, public data only).

Needs TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET in .env. Used for:
  - discovery: which streams are live in the game's category
  - viewer clips: bursts of clips made by viewers (a strong moment signal)
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import httpx

HELIX = "https://api.twitch.tv/helix"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"


class TwitchError(RuntimeError):
    pass


def has_credentials() -> bool:
    return bool(os.environ.get("TWITCH_CLIENT_ID") and os.environ.get("TWITCH_CLIENT_SECRET"))


def parse_time(value: str) -> float:
    """'2026-11-19T18:04:05Z' -> unix seconds."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def format_time(unix: float) -> str:
    return datetime.fromtimestamp(unix, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Helix:
    def __init__(self, client_id: str | None = None, client_secret: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.client_id = client_id or os.environ.get("TWITCH_CLIENT_ID", "")
        self.client_secret = client_secret or os.environ.get("TWITCH_CLIENT_SECRET", "")
        if not (self.client_id and self.client_secret):
            raise TwitchError("TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET are not set in .env")
        # `transport` lets tests answer requests without the internet.
        self.http = httpx.Client(timeout=15, transport=transport)
        self._token, self._token_expiry = "", 0.0
        self._ids: dict[str, str] = {}

    def _auth_headers(self) -> dict:
        if time.time() > self._token_expiry - 60:
            resp = self.http.post(TOKEN_URL, params={"client_id": self.client_id, "client_secret": self.client_secret,
                                                      "grant_type": "client_credentials"})
            if resp.status_code != 200:
                raise TwitchError(f"Twitch login failed ({resp.status_code}): check the client id/secret")
            data = resp.json()
            self._token, self._token_expiry = data["access_token"], time.time() + float(data.get("expires_in", 3600))
        return {"Client-Id": self.client_id, "Authorization": f"Bearer {self._token}"}

    def get(self, endpoint: str, params: dict | list, max_pages: int = 1) -> list[dict]:
        """GET a Helix endpoint and follow pagination for up to `max_pages` pages."""
        items: list[dict] = []
        cursor = None
        for _ in range(max_pages):
            query = list(params.items()) if isinstance(params, dict) else list(params)
            if cursor:
                query.append(("after", cursor))
            resp = self.http.get(f"{HELIX}/{endpoint}", params=query, headers=self._auth_headers())
            if resp.status_code == 429:
                raise TwitchError("Twitch rate limit reached; try again in a minute")
            if resp.status_code != 200:
                raise TwitchError(f"Twitch {endpoint} failed ({resp.status_code}): {resp.text[:200]}")
            body = resp.json()
            items += body.get("data", [])
            cursor = body.get("pagination", {}).get("cursor")
            if not cursor:
                break
        return items

    def game_id(self, name: str) -> str | None:
        data = self.get("games", {"name": name})
        return data[0]["id"] if data else None

    def user_id(self, login: str) -> str | None:
        login = login.lower()
        if login not in self._ids:
            data = self.get("users", {"login": login})
            if not data:
                return None
            self._ids[login] = data[0]["id"]
        return self._ids[login]

    def live_streams(self, game_id: str | None, languages: list[str], pages: int = 3) -> list[dict]:
        """Live streams by viewer count; game_id None = every category."""
        params = ([("game_id", game_id)] if game_id else []) + [("type", "live"), ("first", "100")]
        params += [("language", lang) for lang in languages]
        return self.get("streams", params, max_pages=pages)

    def clips(self, broadcaster_id: str, started_at: float, ended_at: float, pages: int = 5) -> list[dict]:
        return self.get("clips", {"broadcaster_id": broadcaster_id, "first": "100",
                                  "started_at": format_time(started_at), "ended_at": format_time(ended_at)},
                        max_pages=pages)

    def video(self, vod_id: str) -> dict | None:
        data = self.get("videos", {"id": vod_id})
        return data[0] if data else None
