"""Unit tests for pasted links, discovery, the Twitch client and viewer clips."""
import httpx
import pytest

from clipstudio.core.config import load_profile
from clipstudio.core.twitch import Helix, format_time, parse_time
from clipstudio.detect import viewer_clips
from clipstudio.inputs import discovery
from clipstudio.inputs.urls import parse_url
from clipstudio.inputs.vod import parse_clock


@pytest.mark.parametrize("url,platform,kind,channel,video_id", [
    ("https://www.twitch.tv/SomeStreamer", "twitch", "live", "somestreamer", ""),
    ("twitch.tv/somestreamer?ref=abc", "twitch", "live", "somestreamer", ""),
    ("https://www.twitch.tv/videos/2345678901", "twitch", "vod", "", "2345678901"),
    ("https://www.twitch.tv/somestreamer/video/2345678901", "twitch", "vod", "somestreamer", "2345678901"),
    ("https://www.twitch.tv/directory/category/grand-theft-auto-v", "other", "unknown", "", ""),
    ("https://kick.com/xqc", "kick", "live", "xqc", ""),
    ("https://kick.com/xqc/videos/0b1c2d3e-aaaa", "kick", "vod", "xqc", "0b1c2d3e-aaaa"),
    ("https://www.youtube.com/@SomeChannel/live", "youtube", "live", "somechannel", ""),
    ("https://www.youtube.com/watch?v=abc123XYZ", "youtube", "unknown", "", "abc123XYZ"),
    ("https://youtu.be/abc123XYZ", "youtube", "unknown", "", "abc123XYZ"),
    ("https://www.youtube.com/live/abc123XYZ", "youtube", "unknown", "", "abc123XYZ"),
])
def test_parse_url(url, platform, kind, channel, video_id):
    p = parse_url(url)
    assert (p.platform, p.kind, p.channel, p.video_id) == (platform, kind, channel, video_id)


def test_parse_clock():
    assert parse_clock("1:02:03") == 3723
    assert parse_clock("62:03") == 3723
    assert parse_clock("90") == 90
    assert parse_clock(None) is None and parse_clock("") is None


def test_rank_applies_filters_and_watchlist_first(cfg):
    cfg.data["watch"].update({"min_viewers": 100, "max_viewers": 50000, "watchlist": ["CampaignGuy"],
                              "blocklist": ["blocked1"]})
    streams = [discovery.LiveStream("twitch", "small", 20, "en"),
               discovery.LiveStream("twitch", "huge", 90000, "en"),
               discovery.LiveStream("twitch", "blocked1", 5000, "en"),
               discovery.LiveStream("twitch", "mid", 3000, "en"),
               discovery.LiveStream("twitch", "big", 9000, "hi"),
               discovery.LiveStream("twitch", "campaignguy", 10, "en")]
    ranked = [s.channel for s in discovery.rank(cfg, streams)]
    assert ranked == ["campaignguy", "big", "mid"]          # watchlist ignores the viewer floor
    cfg.data["watch"]["watchlist_only"] = True
    assert [s.channel for s in discovery.rank(cfg, streams)] == ["campaignguy"]
    assert discovery.clip_language(cfg, "hi") == "hinglish"
    assert discovery.clip_language(cfg, "en") == "en"


def fake_twitch(requests_seen):
    """A tiny pretend Twitch API."""
    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        path = request.url.path
        if path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer tok"
        if path == "/helix/games":
            return httpx.Response(200, json={"data": [{"id": "999", "name": request.url.params["name"]}]})
        if path == "/helix/streams":
            if request.url.params.get("after") == "page2":
                return httpx.Response(200, json={"data": [
                    {"user_login": "second_page", "viewer_count": 400, "language": "en"}], "pagination": {}})
            return httpx.Response(200, json={"data": [
                {"user_login": "gta_pro", "viewer_count": 5000, "language": "en", "title": "heists",
                 "game_name": "Grand Theft Auto V"},
                {"user_login": "tiny", "viewer_count": 3, "language": "en"},
                {"user_login": "desi_gamer", "viewer_count": 800, "language": "hi"}],
                "pagination": {"cursor": "page2"}})
        if path == "/helix/videos":
            return httpx.Response(200, json={"data": [{"id": "777", "user_id": "42",
                                                       "created_at": "2026-11-19T18:00:00Z"}]})
        if path == "/helix/clips":
            return httpx.Response(200, json={"data": [
                {"video_id": "777", "vod_offset": 100, "duration": 30, "created_at": "2026-11-19T18:02:10Z"},
                {"video_id": "777", "vod_offset": 104, "duration": 30, "created_at": "2026-11-19T18:02:14Z"},
                {"video_id": "777", "vod_offset": None, "duration": 30, "created_at": "2026-11-19T18:03:00Z"},
                {"video_id": "555", "vod_offset": 50, "duration": 30, "created_at": "2026-11-19T18:03:00Z"}]})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_discovery_across_all_categories_skips_gambling(cfg):
    seen = []
    helix = Helix("id", "secret", transport=fake_twitch(seen))
    streams = discovery.discover_twitch(cfg, load_profile(cfg), helix)          # default: every category
    req = next(r for r in seen if r.url.path == "/helix/streams")
    assert "game_id" not in req.url.params and not any(r.url.path == "/helix/games" for r in seen)
    assert [s.channel for s in streams] == ["gta_pro", "desi_gamer", "second_page"]
    assert streams[0].game == "Grand Theft Auto V"
    cfg.data["watch"]["exclude_categories"] = ["Grand Theft Auto V"]
    assert "gta_pro" not in [s.channel for s in discovery.discover_twitch(cfg, load_profile(cfg), helix)]


def test_discovery_through_the_twitch_api(cfg):
    seen = []
    helix = Helix("id", "secret", transport=fake_twitch(seen))
    streams = discovery.discover_twitch(cfg, load_profile(cfg, "gta6"), helix)  # one game picked with --profile
    assert [s.channel for s in streams] == ["gta_pro", "desi_gamer", "second_page"]    # 'tiny' filtered out
    stream_req = next(r for r in seen if r.url.path == "/helix/streams")
    assert stream_req.url.params.get_list("language") == ["en", "hi"]
    assert sum(1 for r in seen if r.url.path == "/oauth2/token") == 1                  # token reused


def test_vod_viewer_clips_and_heat():
    helix = Helix("id", "secret", transport=fake_twitch([]))
    times = viewer_clips.vod_clip_times(helix, "777")
    assert times == [118.0, 122.0]                  # only this VOD's clips, with an offset
    heat = viewer_clips.heat_series(times + [119, 119.5, 120, 121, 123], bucket=5, n=40)
    assert heat[23] == 3                            # 115-120 s: 118, 119, 119.5
    assert heat[24] == 4                            # 120-125 s: 120, 121, 122, 123
    assert viewer_clips.heat_series([61] * 9, bucket=5, n=20)[12] == 5    # capped at 5


def test_live_viewer_clips_use_creation_time():
    helix = Helix("id", "secret", transport=fake_twitch([]))
    origin = parse_time("2026-11-19T18:00:00Z")
    times = viewer_clips.live_clip_times(helix, "42", origin, origin + 600, origin)
    assert times[0] == pytest.approx(130 - 12)      # created 130 s in, moment 40% of 30 s earlier
    assert format_time(origin) == "2026-11-19T18:00:00Z"
