"""Understands any pasted stream / VOD link.

    https://www.twitch.tv/somestreamer             -> twitch live
    https://www.twitch.tv/videos/2345678901        -> twitch VOD
    https://kick.com/somestreamer                  -> kick live
    https://kick.com/somestreamer/videos/<uuid>    -> kick VOD
    https://www.youtube.com/@channel/live          -> youtube live
    https://www.youtube.com/watch?v=<id>           -> youtube "unknown" (yt-dlp decides live vs VOD)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

TWITCH_RESERVED = {"directory", "videos", "settings", "subscriptions", "inventory", "wallet", "downloads",
                   "search", "p", "jobs", "turbo", "prime", "friends", "messages", "following"}


@dataclass
class ParsedURL:
    url: str
    platform: str          # twitch | kick | youtube | other
    kind: str              # live | vod | unknown
    channel: str = ""      # streamer handle (lowercase)
    video_id: str = ""


def parse_url(url: str) -> ParsedURL:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    parts = [p for p in u.path.split("/") if p]

    if host.endswith("twitch.tv"):
        if host.startswith("clips.") or (len(parts) >= 2 and parts[1] == "clip"):
            return ParsedURL(url, "twitch", "vod", parts[0].lower() if parts and not host.startswith("clips.") else "",
                             parts[-1] if parts else "")
        if len(parts) >= 2 and parts[0] == "videos" and parts[1].isdigit():
            return ParsedURL(url, "twitch", "vod", "", parts[1])
        if len(parts) >= 3 and parts[1] == "video" and parts[2].isdigit():
            return ParsedURL(url, "twitch", "vod", parts[0].lower(), parts[2])
        if parts and parts[0].lower() not in TWITCH_RESERVED and re.fullmatch(r"\w{3,25}", parts[0]):
            return ParsedURL(url, "twitch", "live", parts[0].lower())

    if host.endswith("kick.com"):
        if len(parts) >= 3 and parts[1] == "videos":
            return ParsedURL(url, "kick", "vod", parts[0].lower(), parts[2])
        if len(parts) >= 2 and parts[0] == "video":
            return ParsedURL(url, "kick", "vod", "", parts[1])
        if len(parts) == 1:
            return ParsedURL(url, "kick", "live", parts[0].lower())

    if host in ("youtube.com", "youtu.be", "music.youtube.com"):
        if host == "youtu.be" and parts:
            return ParsedURL(url, "youtube", "unknown", "", parts[0])
        if parts and parts[0] == "watch":
            return ParsedURL(url, "youtube", "unknown", "", parse_qs(u.query).get("v", [""])[0])
        if len(parts) >= 2 and parts[0] in ("live", "shorts"):
            return ParsedURL(url, "youtube", "unknown", "", parts[1])
        if parts and parts[-1] == "live" and (parts[0].startswith("@") or parts[0] in ("channel", "c")):
            handle = parts[0].lstrip("@") if parts[0].startswith("@") else parts[1]
            return ParsedURL(url, "youtube", "live", handle.lower())

    return ParsedURL(url, "other", "unknown")
