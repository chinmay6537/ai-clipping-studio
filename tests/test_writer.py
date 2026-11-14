"""Unit tests for the writer, campaigns and export packs."""
import zipfile

from clipstudio.campaigns import briefs
from clipstudio.core import db as dbmod
from clipstudio.publish import export_pack
from clipstudio.writer.metadata import platform_texts, write_metadata

META = {"title": "He tried to outrun 5 stars on a scooter", "caption": "This did not go to plan.",
        "hashtags": ["GTA6", "GTA", "gaming", "scooter", "chase", "fail"], "question": "Would you have bailed?"}


def campaign(**kw):
    base = dict(name="Launch", streamers=["teststreamer"], required_tags=["#BrandGTA"],
                required_text="Sponsored by Brand", allowed_platforms=["tiktok", "youtube"])
    base.update(kw)
    return briefs.Campaign(**base)


def test_offline_metadata_is_filled(cfg):
    from clipstudio.core.config import load_profile
    meta = write_metadata({"title": "Chase"}, "He had ONE job", "hinglish", load_profile(cfg),
                          type("Fake", (), {"name": "fake"})(), cfg)
    assert meta["title"] == "He had ONE job" and meta["hashtags"] and meta["question"]


def test_platform_texts_carry_credit_disclosure_and_fit_limits(cfg):
    texts = platform_texts(META, ["youtube", "tiktok", "instagram", "x"], "twitch.tv/someone", True, "en", cfg)
    assert texts["youtube"]["title"].endswith("#Shorts") and len(texts["youtube"]["title"]) <= 100
    for p, t in texts.items():
        assert "twitch.tv/someone" in t["text"]                       # streamer credit everywhere
        assert "AI-generated" in t["text"]                            # AI voice disclosed everywhere
        assert len(t["text"]) <= cfg.get(f"publish.limits.{p}")
        assert t["pinned_comment"] == META["question"]
    assert texts["instagram"]["text"].count("#") <= cfg.get("publish.max_hashtags.instagram")
    no_voice = platform_texts(META, ["tiktok"], "twitch.tv/someone", False, "en", cfg)
    assert "AI-generated" not in no_voice["tiktok"]["text"]


def test_required_campaign_parts_survive_tight_limits(cfg):
    long_meta = dict(META, title="x" * 400)
    texts = platform_texts(long_meta, ["x"], "twitch.tv/someone", True, "en", cfg, campaign())
    text = texts["x"]["text"]
    assert len(text) <= 280
    assert "#BrandGTA" in text and "Sponsored by Brand" in text and "twitch.tv/someone" in text
    assert briefs.problems(campaign(allowed_platforms=[]), 30, ["x"], texts) == []


def test_campaign_problems_catch_rejections(cfg):
    c = campaign(min_seconds=20, max_seconds=40)
    texts = {"instagram": {"text": "no tags here"}}
    found = briefs.problems(c, 50, ["instagram"], texts)
    assert any("maximum is 40" in p for p in found)
    assert any("does not allow instagram" in p for p in found)
    assert any("#BrandGTA is missing" in p for p in found)
    assert briefs.problems(campaign(deadline="2000-01-01"), 30, [], {})[0].startswith("campaign 'Launch' ended")


def test_campaign_matching_and_length_rules(cfg, tmp_path):
    conn = dbmod.connect(tmp_path / "c.db")
    briefs.create(conn, campaign(streamers=["TestStreamer"], languages=["en"], min_seconds=20, max_seconds=30))
    found = briefs.find_for(conn, "teststreamer", "en")
    assert found and found.name == "Launch"
    assert briefs.find_for(conn, "teststreamer", "hinglish") is None      # language not covered
    assert briefs.find_for(conn, "someoneelse", "en") is None
    assert briefs.length_overrides(found) == {"story.min_seconds": 20.0, "story.max_seconds": 30.0}


def test_export_pack_contents(cfg, tmp_path):
    cfg.data["paths"]["export"] = str(tmp_path / "export")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake mp4")
    texts = platform_texts(META, ["youtube", "tiktok"], "twitch.tv/someone", True, "en", cfg, campaign())
    zip_path = export_pack.build(cfg, {"id": 7, "path": str(video), "language": "en", "voice": True}, texts, campaign())
    names = zipfile.ZipFile(zip_path).namelist()
    assert sorted(n.split("/")[1] for n in names) == ["CHECKLIST.txt", "clip_00007_en.mp4", "tiktok.txt", "youtube.txt"]
    folder = zip_path.with_suffix("")
    assert (folder / "youtube.txt").read_text().startswith(texts["youtube"]["title"])
    checklist = (folder / "CHECKLIST.txt").read_text()
    assert "AI-generated content label" in checklist and "CAMPAIGN: Launch" in checklist
