"""Setup check tests (no network: stand-ins for Claude, Twitch and Telegram)."""
from clipstudio import doctor
from clipstudio.core import db as dbmod
from clipstudio.core.config import load_profile


def test_offline_checks_run_and_explain(cfg):
    results = doctor.run_checks(cfg, dbmod.connect(cfg.path("paths.database", "")), network=False)
    names = {r["check"] for r in results}
    assert {"tool ffmpeg", "speech-to-text", "disk space", "game profile", "posting accounts"} <= names
    assert all(r["status"] in ("ok", "warn", "fail") for r in results)
    assert all(r["fix"] for r in results if r["status"] == "fail")       # every problem says how to fix it


def test_claude_key(cfg, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert doctor.check_anthropic(cfg)[0][1] == "fail"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    class Models:
        def __init__(self, bad=False):
            self.bad, self.seen = bad, []

        def retrieve(self, model):
            if self.bad:
                raise RuntimeError("authentication_error: invalid x-api-key")
            self.seen.append(model)

    good = type("Client", (), {})()
    good.models = Models()
    assert [r[1] for r in doctor.check_anthropic(cfg, good)] == ["ok", "ok"]
    assert good.models.seen == [cfg.get("llm.cheap_model"), cfg.get("llm.strong_model")]
    bad = type("Client", (), {})()
    bad.models = Models(bad=True)
    assert "did not work" in doctor.check_anthropic(cfg, bad)[0][2]


def test_twitch_category_and_live_streams(cfg, monkeypatch):
    monkeypatch.setenv("TWITCH_CLIENT_ID", "id")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret")

    class Helix:
        def __init__(self, game=True, live=3):
            self.game, self.live = game, live

        def game_id(self, name):
            return "1" if self.game else None

        def live_streams(self, game_id, languages, pages=1):
            return [{}] * self.live

    profile = load_profile(cfg, "gta5")
    assert doctor.check_twitch(cfg, profile, Helix())[0][1] == "ok"
    assert doctor.check_twitch(cfg, profile, Helix(live=0))[0][1] == "warn"
    assert "no category" in doctor.check_twitch(cfg, profile, Helix(game=False))[0][2]


def test_telegram_pairing_state(cfg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    class Api:
        def call(self, method, **kw):
            return {"username": "myclipsbot"}

    status, detail, fix = doctor.check_telegram(cfg, Api())[0][1:]
    assert status == "warn" and "not paired" in detail and "/start" in fix
