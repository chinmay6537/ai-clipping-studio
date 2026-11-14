"""Telegram bot tests against a fake Telegram API (no internet, no real bot)."""
import json
import time

import httpx
import pytest

from clipstudio.core import db as dbmod
from clipstudio.dashboard.app import get_token
from clipstudio.notify.telegram import REASONS, TelegramAPI, TelegramBot
from clipstudio.pipeline import Context, process_video
from tests.sample import make_sample

OWNER, STRANGER = 111, 999


class FakeTelegram:
    """Records every call; hands out queued updates."""

    def __init__(self):
        self.calls, self.updates, self.next_id = [], [], 100

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if request.headers.get("content-type", "").startswith("application/json"):
            payload = json.loads(request.content or b"{}")
        else:
            payload = {"multipart": request.content.decode("latin-1")}
        self.calls.append((method, payload))
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": out})
        if method in ("sendMessage", "sendVideo"):
            self.next_id += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self.next_id}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self, method):
        return [p for m, p in self.calls if m == method]


class RunNow:
    """Runs re-render jobs immediately instead of in the background."""
    def submit(self, fn):
        fn()


@pytest.fixture
def setup(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                  channel="teststreamer", platform="twitch", log=lambda *_: None)
    fake = FakeTelegram()
    api = TelegramAPI("TOKEN", transport=httpx.MockTransport(fake.handler))
    bot = TelegramBot(cfg, api, log=lambda *_: None, executor=RunNow(),
                      context_factory=lambda: Context.create(cfg, log=lambda *_: None))
    return bot, fake, cfg


def message(chat, text, reply_to=None, update_id=[1]):
    update_id[0] += 1
    msg = {"message_id": update_id[0] + 5000, "chat": {"id": chat}, "text": text}
    if reply_to:
        msg["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": update_id[0], "message": msg}


def press(chat, message_id, data, update_id=[10_000]):
    update_id[0] += 1
    return {"update_id": update_id[0], "callback_query": {"id": f"cb{update_id[0]}", "data": data,
                                                          "message": {"message_id": message_id, "chat": {"id": chat}}}}


def pair(bot, fake, cfg):
    fake.updates = [message(OWNER, f"/start {get_token(cfg)}")]
    bot.poll_once(0)


def test_pairing_needs_the_dashboard_token(setup):
    bot, fake, cfg = setup
    fake.updates = [message(STRANGER, "/start wrong-token")]
    bot.poll_once(0)
    assert bot.chat_id is None
    assert bot.push_new_clips() == 0                              # nothing goes out before pairing
    pair(bot, fake, cfg)
    assert bot.chat_id == OWNER and "Paired" in fake.sent("sendMessage")[-1]["text"]


def test_new_clip_arrives_once_with_buttons(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    assert bot.push_new_clips() == 1
    assert bot.push_new_clips() == 0                              # never sent twice
    video = fake.sent("sendVideo")[0]["multipart"]
    assert "Clip 1" in video and '"callback_data": "a:1"' in video and '"h:1:2"' in video


def test_approve_button_schedules_the_clip(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    bot.push_new_clips()
    fake.updates = [press(OWNER, 101, "a:1")]
    bot.poll_once(0)
    conn = dbmod.connect(cfg.path("paths.database", ""))
    assert conn.execute("SELECT status FROM clips WHERE id = 1").fetchone()[0] == "approved"
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE status = 'scheduled'").fetchone()[0] == 4
    assert "Scheduled:" in fake.sent("sendMessage")[-1]["text"]


def test_reject_asks_for_a_reason(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    bot.push_new_clips()
    fake.updates = [press(OWNER, 101, "r:1")]
    bot.poll_once(0)
    keyboard = fake.sent("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"]
    assert [row[0]["text"] for row in keyboard[:-1]] == REASONS
    fake.updates = [press(OWNER, 101, "rr:1:2")]
    bot.poll_once(0)
    row = dbmod.connect(cfg.path("paths.database", "")).execute("SELECT status, reject_reason FROM clips").fetchone()
    assert tuple(row) == ("rejected", REASONS[2])


def test_strangers_cannot_press_buttons(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    fake.updates = [press(STRANGER, 101, "a:1")]
    bot.poll_once(0)
    assert dbmod.connect(cfg.path("paths.database", "")).execute("SELECT status FROM clips").fetchone()[0] == "review"
    assert fake.sent("answerCallbackQuery")[-1]["text"] == "This bot is private."


def test_hook_button_re_renders_and_sends_the_new_version(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    bot.push_new_clips()
    fake.updates = [press(OWNER, 101, "h:1:2")]
    bot.poll_once(0)
    row = dbmod.connect(cfg.path("paths.database", "")).execute("SELECT status, version, hooks, hook FROM clips").fetchone()
    assert row["version"] == 2 and row["hook"] == json.loads(row["hooks"])[2]["text"]
    assert bot.push_new_clips() == 1                              # the new render arrives as a new video


def test_due_post_reminder_and_reply_with_link(setup):
    bot, fake, cfg = setup
    pair(bot, fake, cfg)
    conn = dbmod.connect(cfg.path("paths.database", ""))
    from clipstudio import review
    review.approve_clip(conn, cfg, 1, ["tiktok"])
    conn.execute("UPDATE posts SET scheduled_at = ?", (time.time() - 60,))     # make it due now
    conn.commit()
    assert bot.push_due_posts() == 1 and bot.push_due_posts() == 0
    reminder = fake.sent("sendMessage")[-1]
    assert "Post on TikTok" in reminder["text"] and "Credit: twitch.tv/teststreamer" in reminder["text"]
    reminder_id = fake.next_id
    fake.updates = [message(OWNER, "https://www.tiktok.com/@me/video/123", reply_to=reminder_id)]
    bot.poll_once(0)
    post = conn.execute("SELECT status, url FROM posts").fetchone()
    assert tuple(post) == ("posted", "https://www.tiktok.com/@me/video/123")
