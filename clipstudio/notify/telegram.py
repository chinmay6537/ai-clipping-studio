"""Telegram bot: review clips and get your posting reminders on your phone.

  - every new clip arrives as a video with Approve / Reject / Hook 1-3 buttons
  - when a scheduled post is due, the video arrives (save it to your gallery)
    with the ready-to-paste caption; reply with the post link to mark it posted

Setup: create a bot with @BotFather, put TELEGRAM_BOT_TOKEN in .env, start
the studio, then send your bot:  /start <dashboard token>
That pairs the bot with your chat; it ignores everyone else.

Uses long polling (getUpdates), so no public web address is needed.
"""
from __future__ import annotations

import html
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from .. import review
from ..core import db as dbmod
from ..core.config import Config
from ..edit.quickfix import FixError, apply_fix

API = "https://api.telegram.org"
MAX_VIDEO_BYTES = 49 * 1024 * 1024          # bots may upload up to 50 MB
PLATFORM_NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram", "x": "X"}
REASONS = ["boring / no payoff", "wrong moment or cut", "hook doesn't fit", "bad edit or audio", "other"]


class TelegramError(RuntimeError):
    pass


class TelegramAPI:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self.base = f"{API}/bot{token}"
        self.http = httpx.Client(timeout=40, transport=transport)

    def call(self, method: str, files: dict | None = None, **params):
        data = {k: v for k, v in params.items() if v is not None}
        if files:
            # multipart: nested values (keyboards) must be JSON strings
            import json
            data = {k: json.dumps(v) if isinstance(v, (dict, list)) else str(v) for k, v in data.items()}
            resp = self.http.post(f"{self.base}/{method}", data=data, files=files)
        else:
            resp = self.http.post(f"{self.base}/{method}", json=data)
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if not body.get("ok"):
            raise TelegramError(f"{method} failed: {body.get('description', resp.status_code)}")
        return body["result"]

    def updates(self, offset: int, timeout: int) -> list[dict]:
        return self.call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])

    def send_message(self, chat_id, text: str, keyboard=None, reply_to: int | None = None) -> dict:
        return self.call("sendMessage", chat_id=chat_id, text=text[:4096], parse_mode="HTML",
                         reply_markup={"inline_keyboard": keyboard} if keyboard else None,
                         reply_parameters={"message_id": reply_to} if reply_to else None)

    def send_video(self, chat_id, path: str, caption: str, keyboard=None) -> dict:
        with open(path, "rb") as f:
            return self.call("sendVideo", files={"video": (Path(path).name, f, "video/mp4")}, chat_id=chat_id,
                             caption=caption[:1024], parse_mode="HTML", supports_streaming=True,
                             reply_markup={"inline_keyboard": keyboard} if keyboard else None)

    def remove_buttons(self, chat_id, message_id: int) -> None:
        try:
            self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                      reply_markup={"inline_keyboard": []})
        except TelegramError:
            pass                                    # message too old to edit: harmless

    def set_buttons(self, chat_id, message_id: int, keyboard) -> None:
        self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                  reply_markup={"inline_keyboard": keyboard})

    def answer(self, callback_id: str, text: str = "") -> None:
        try:
            self.call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])
        except TelegramError:
            pass


def button(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def when(unix: float) -> str:
    lt, now = time.localtime(unix), time.localtime()
    day = "today" if lt[:3] == now[:3] else time.strftime("%a %d %b", lt)
    return f"{day} {time.strftime('%H:%M', lt)}"


class TelegramBot:
    def __init__(self, cfg: Config, api: TelegramAPI, log=print, context_factory=None, executor=None):
        self.cfg, self.api, self.log = cfg, api, log
        self.db_path = cfg.path("paths.database", "data/studio.db")
        self.conn = dbmod.connect(self.db_path)
        self.offset = 0
        self.renders = executor or ThreadPoolExecutor(max_workers=1)
        self._context_factory = context_factory
        self._local = threading.local()
        self._stop = threading.Event()
        self._next_push = 0.0

    # ---- pairing ------------------------------------------------------------------
    @property
    def chat_file(self) -> Path:
        return self.db_path.parent / "telegram_chat"

    @property
    def chat_id(self) -> int | None:
        value = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or \
            (self.chat_file.read_text().strip() if self.chat_file.exists() else "")
        return int(value) if value.lstrip("-").isdigit() else None

    def pair(self, chat_id: int, token: str) -> bool:
        from ..dashboard.app import get_token

        if token and token == get_token(self.cfg):
            self.chat_file.write_text(str(chat_id))
            return True
        return False

    # ---- incoming: messages and button presses ------------------------------------------
    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self.handle_button(update["callback_query"])
        elif "message" in update:
            self.handle_message(update["message"])

    def handle_message(self, msg: dict) -> None:
        chat = msg["chat"]["id"]
        text = (msg.get("text") or "").strip()
        if text.startswith("/start"):
            token = text.split(maxsplit=1)[1] if " " in text else ""
            if self.pair(chat, token):
                self.api.send_message(chat, "Paired. New clips and posting reminders will arrive here.")
            elif self.chat_id != chat:
                self.api.send_message(chat, "Send <code>/start &lt;dashboard token&gt;</code> to pair this private bot.")
            return
        if chat != self.chat_id:
            return                                    # not the owner: ignore silently
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        if reply_to and text.startswith(("http://", "https://")):
            row = self.conn.execute("SELECT ref_id FROM telegram_sent WHERE kind = 'post' AND message_id = ? "
                                    "AND chat_id = ?", (reply_to, chat)).fetchone()
            if row is None:
                self.api.send_message(chat, "Reply with the link to the reminder message of that post.")
                return
            try:
                review.mark_posted(self.conn, row["ref_id"], text)
                self.api.send_message(chat, "Marked as posted ✅", reply_to=msg["message_id"])
            except review.ReviewError as e:
                self.api.send_message(chat, html.escape(str(e)))
        elif text == "/queue":
            due = self.conn.execute("SELECT COUNT(*) FROM posts WHERE status = 'scheduled' AND scheduled_at <= ?",
                                    (time.time(),)).fetchone()[0]
            waiting = self.conn.execute("SELECT COUNT(*) FROM clips WHERE status = 'review'").fetchone()[0]
            self.api.send_message(chat, f"{waiting} clip(s) to review, {due} post(s) due.")

    def handle_button(self, cb: dict) -> None:
        chat = cb["message"]["chat"]["id"]
        message_id = cb["message"]["message_id"]
        if chat != self.chat_id:
            self.api.answer(cb["id"], "This bot is private.")
            return
        action, _, rest = cb.get("data", "").partition(":")
        try:
            if action == "a":                         # approve with your default platforms
                result = review.approve_clip(self.conn, self.cfg, int(rest))
                self.api.remove_buttons(chat, message_id)
                slots = ", ".join(f"{PLATFORM_NAMES[p['platform']]} {when(p['scheduled_at'])}" for p in result["scheduled"])
                extra = ("\nSkipped: " + "; ".join(result["problems"])) if result["problems"] else ""
                self.api.answer(cb["id"], "Approved")
                self.api.send_message(chat, f"✅ Clip {rest} approved. Scheduled: {html.escape(slots)}{html.escape(extra)}",
                                      reply_to=message_id)
            elif action == "r":                       # show the reasons
                self.api.set_buttons(chat, message_id, [[button(r, f"rr:{rest}:{i}")] for i, r in enumerate(REASONS)]
                                     + [[button("« Back", f"back:{rest}")]])
                self.api.answer(cb["id"])
            elif action == "rr":
                clip_id, _, i = rest.partition(":")
                review.reject_clip(self.conn, int(clip_id), REASONS[int(i)])
                self.api.remove_buttons(chat, message_id)
                self.api.answer(cb["id"], f"Rejected: {REASONS[int(i)]}")
            elif action == "back":
                row = review.clip_row(self.conn, int(rest))
                self.api.set_buttons(chat, message_id, self.clip_buttons(row))
                self.api.answer(cb["id"])
            elif action == "h":                       # swap the hook -> re-render -> new video arrives
                clip_id, _, i = rest.partition(":")
                plan = dbmod.loads(review.clip_row(self.conn, int(clip_id))["plan"], {}) or {}
                if int(i) == plan.get("hook_index", 0):
                    self.api.answer(cb["id"], "That hook is already on the clip")
                    return
                self.start_fix(chat, message_id, int(clip_id), int(i))
                self.api.answer(cb["id"], f"Re-rendering with hook {int(i) + 1}…")
            elif action == "s":                       # skip a scheduled post
                review.skip_post(self.conn, int(rest))
                self.api.remove_buttons(chat, message_id)
                self.api.answer(cb["id"], "Skipped")
            else:
                self.api.answer(cb["id"])
        except review.ReviewError as e:
            self.api.remove_buttons(chat, message_id)
            self.api.answer(cb["id"], str(e))

    def start_fix(self, chat: int, message_id: int, clip_id: int, hook_index: int) -> None:
        row = review.clip_row(self.conn, clip_id)
        if row["status"] != "review":
            raise review.ReviewError(f"clip is '{row['status']}' and cannot be changed")
        dbmod.update(self.conn, "clips", clip_id, status="rendering")
        self.api.remove_buttons(chat, message_id)

        def job():
            ctx = self._context()
            try:
                apply_fix(ctx, clip_id, hook_index=hook_index)
            except Exception as e:                      # FixError, ffmpeg failure, ...
                dbmod.update(ctx.conn, "clips", clip_id, status="review")
                message = str(e) if isinstance(e, FixError) else f"re-render failed: {e}"
                self.api.send_message(chat, f"Clip {clip_id}: {html.escape(message[:300])}")

        self.renders.submit(job)

    def _context(self):
        if not hasattr(self._local, "ctx"):
            from ..pipeline import Context
            self._local.ctx = (self._context_factory or (lambda: Context.create(self.cfg, log=self.log)))()
        return self._local.ctx

    # ---- outgoing: new clips and due posts ------------------------------------------------
    def clip_buttons(self, row) -> list:
        plan = dbmod.loads(row["plan"], {}) or {}
        hooks = dbmod.loads(row["hooks"], []) or []
        current = plan.get("hook_index", 0)
        rows = [[button("✅ Approve", f"a:{row['id']}"), button("❌ Reject", f"r:{row['id']}")]]
        if "source_words" in plan and len(hooks) > 1:
            rows.append([button(("• " if i == current else "") + f"Hook {i + 1}", f"h:{row['id']}:{i}")
                         for i in range(len(hooks))])
        return rows

    def clip_caption(self, row) -> str:
        moment = self.conn.execute(
            "SELECT m.virality, m.moment_type, s.channel, s.platform FROM moments m "
            "LEFT JOIN streams s ON s.id = m.stream_id WHERE m.id = ?", (row["moment_id"],)).fetchone()
        critic = dbmod.loads(row["critic"], {}) or {}
        hooks = dbmod.loads(row["hooks"], []) or []
        lines = [f"🎬 <b>Clip {row['id']}</b> · {'English' if row['language'] == 'en' else 'Hinglish'} · "
                 f"{row['duration'] or 0:.0f}s"]
        scores = []
        if moment and moment["virality"] is not None:
            scores.append(f"virality {moment['virality']:.0f}")
        if critic.get("overall") is not None:
            scores.append(f"critic {critic['overall']}/10")
        if scores:
            lines.append(" · ".join(scores))
        if moment and moment["channel"]:
            lines.append(html.escape(f"{(moment['moment_type'] or '').replace('_', ' ')} · "
                                     f"{moment['platform']}/{moment['channel']}"))
        lines.append(f"Hook: <b>{html.escape(row['hook'] or '')}</b>")
        for i, h in enumerate(hooks):
            lines.append(html.escape(f"{i + 1}. {h['text']}"))
        return "\n".join(lines)

    def already_sent(self, kind: str, ref_id: int, version: int = 1) -> bool:
        return self.conn.execute("SELECT 1 FROM telegram_sent WHERE kind = ? AND ref_id = ? AND version = ?",
                                 (kind, ref_id, version)).fetchone() is not None

    def record(self, kind: str, ref_id: int, version: int, chat: int, message_id: int) -> None:
        dbmod.insert(self.conn, "telegram_sent", kind=kind, ref_id=ref_id, version=version, chat_id=chat,
                     message_id=message_id)

    def push_new_clips(self) -> int:
        chat = self.chat_id
        if chat is None:
            return 0
        sent = 0
        for row in self.conn.execute("SELECT * FROM clips WHERE status = 'review' ORDER BY id").fetchall():
            version = row["version"] or 1
            if self.already_sent("clip", row["id"], version) or not row["path"] or not Path(row["path"]).exists():
                continue
            caption, buttons = self.clip_caption(row), self.clip_buttons(row)
            if Path(row["path"]).stat().st_size <= MAX_VIDEO_BYTES:
                msg = self.api.send_video(chat, row["path"], caption, buttons)
            else:
                msg = self.api.send_message(chat, caption + "\n(video too big for Telegram - watch it in the dashboard)",
                                            buttons)
            self.record("clip", row["id"], version, chat, msg["message_id"])
            sent += 1
        return sent

    def push_due_posts(self) -> int:
        chat = self.chat_id
        if chat is None or not self.cfg.get("telegram.notify_due_posts", True):
            return 0
        sent = 0
        rows = self.conn.execute("SELECT p.*, a.handle FROM posts p LEFT JOIN accounts a ON a.id = p.account_id "
                                 "WHERE p.status = 'scheduled' AND p.scheduled_at <= ? ORDER BY p.scheduled_at",
                                 (time.time(),)).fetchall()
        for post in rows:
            if self.already_sent("post", post["id"]):
                continue
            clip = self.conn.execute("SELECT * FROM clips WHERE id = ?", (post["clip_id"],)).fetchone()
            text = ((dbmod.loads(clip["metadata"], {}) or {}).get("texts", {}) or {}).get(post["platform"], {})
            caption = "\n\n".join(x for x in (text.get("title"), text.get("text")) if x)
            where = f"{PLATFORM_NAMES[post['platform']]}" + (f" (@{post['handle']})" if post["handle"] else "")
            if clip and clip["path"] and Path(clip["path"]).exists() and \
                    Path(clip["path"]).stat().st_size <= MAX_VIDEO_BYTES:
                self.api.send_video(chat, clip["path"], f"⏰ Time to post on {html.escape(where)} · clip {clip['id']}")
            body = (f"⏰ <b>Post on {html.escape(where)}</b> (clip {post['clip_id']})\n\n"
                    f"<pre>{html.escape(caption)}</pre>\n")
            if text.get("pinned_comment"):
                body += f"Pinned comment: {html.escape(text['pinned_comment'])}\n"
            if post["delivery"] == "tiktok_drafts":
                body += "\nIt is already in your TikTok drafts: open TikTok, add a trending sound, post."
            body += "\nReply to this message with the post link once it is live."
            msg = self.api.send_message(chat, body, [[button("Skip this post", f"s:{post['id']}")]])
            self.record("post", post["id"], 1, chat, msg["message_id"])
            sent += 1
        return sent

    # ---- the loop -------------------------------------------------------------------------------
    def poll_once(self, timeout: int = 20) -> None:
        for update in self.api.updates(self.offset, timeout):
            self.offset = max(self.offset, update["update_id"] + 1)
            try:
                self.handle(update)
            except Exception as e:                      # one bad update must not stop the bot
                self.log(f"telegram: could not handle an update: {e}")

    def push(self) -> None:
        self.push_new_clips()
        self.push_due_posts()

    def run(self) -> None:
        if self.chat_id is None:
            self.log("telegram: not paired yet - send your bot:  /start <dashboard token>")
        backoff = 5
        while not self._stop.is_set():
            try:
                self.poll_once()
                if time.time() >= self._next_push:
                    self._next_push = time.time() + float(self.cfg.get("telegram.push_every_seconds", 15))
                    self.push()
                backoff = 5
            except (TelegramError, httpx.HTTPError) as e:
                self.log(f"telegram: {e} (retrying in {backoff}s)")
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 300)

    def stop(self) -> None:
        self._stop.set()


def start_bot(cfg: Config, log=print) -> TelegramBot | None:
    """Starts the bot in the background if TELEGRAM_BOT_TOKEN is set."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or not cfg.get("telegram.enabled", True):
        return None
    bot = TelegramBot(cfg, TelegramAPI(token), log)
    threading.Thread(target=bot.run, daemon=True, name="telegram").start()
    return bot
