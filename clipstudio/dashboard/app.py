"""Review dashboard: watch once, approve.

A small FastAPI app plus one HTML page (no build step). Works on the laptop
and on a phone on the same Wi-Fi; a secret token keeps others on the
network out.

    python -m clipstudio dashboard          (review only)
    python -m clipstudio run                (watcher + dashboard in one process)
"""
from __future__ import annotations

import os
import secrets
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..campaigns import briefs
from ..core import db as dbmod
from ..core.config import Config
from ..edit.quickfix import FixError, apply_fix
from ..inputs.urls import parse_url
from ..inputs.vod import parse_clock
from .. import review
from ..publish import scheduler
from ..writer.metadata import PLATFORMS

STATIC = Path(__file__).parent / "static"
REJECT_REASONS = ["boring / no payoff", "wrong moment or cut", "hook doesn't fit", "bad edit or audio",
                  "misleading", "sensitive content", "duplicate", "other"]


def get_token(cfg: Config) -> str:
    """DASHBOARD_TOKEN from .env, or a generated one saved in data/dashboard_token."""
    token = os.environ.get("DASHBOARD_TOKEN", "").strip()
    if token:
        return token
    path = cfg.path("paths.database", "data/studio.db").parent / "dashboard_token"
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(16)
    path.write_text(token)
    return token


def lan_address() -> str:
    """This computer's address on the Wi-Fi (what the phone should open)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))       # no packet is sent; this just picks the right interface
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class ApproveBody(BaseModel):
    platforms: list[str]


class RejectBody(BaseModel):
    reason: str


class FixBody(BaseModel):
    hook_index: int | None = None
    voice: bool | None = None
    trim_start: float = 0.0
    trim_end: float = 0.0
    layout: str | None = None
    memes: bool | None = None
    style: str | None = None


class PostedBody(BaseModel):
    url: str


class AccountBody(BaseModel):
    platform: str
    language: str
    handle: str
    new_account: bool = True


class PauseBody(BaseModel):
    reason: str = ""


class StatsBody(BaseModel):
    views: int | None = None
    viewed_vs_swiped: float | None = None
    avg_pct_viewed: float | None = None
    hold_3s: float | None = None
    completion: float | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    earnings: float | None = None


class InputBody(BaseModel):
    url: str
    language: str = "en"
    start: str | None = None
    end: str | None = None


class LinkJobBody(BaseModel):
    url: str
    language: str = "en"
    finder: str = "auto"
    max_clips: int = 5
    start: str | None = None
    end: str | None = None


class CampaignBody(BaseModel):
    name: str
    marketplace: str = ""
    rate_per_1k: float = 0.0
    min_payout: float = 0.0
    max_payout: float = 0.0
    streamers: list[str] = []
    required_tags: list[str] = []
    required_text: str = ""
    required_mentions: list[str] = []
    allowed_platforms: list[str] = []
    languages: list[str] = []
    min_seconds: float = 0.0
    max_seconds: float = 0.0
    budget: float = 0.0
    deadline: str = ""


def create_app(cfg: Config, context_factory=None, start_jobs: bool = True) -> FastAPI:
    """Builds the app. `context_factory` makes a pipeline Context for re-renders
    (tests pass one with offline settings)."""
    from ..pipeline import Context

    app = FastAPI(title="AI Clipping Studio", docs_url=None, redoc_url=None)
    token = get_token(cfg)
    from ..jobs import JobRunner
    job_runner = JobRunner(cfg, log=print) if start_jobs else None
    if job_runner:
        job_runner.start()
    app.state.job_runner = job_runner
    db_path = cfg.path("paths.database", "data/studio.db")
    renderer = ThreadPoolExecutor(max_workers=1)          # one re-render at a time (CPU)
    fix_errors: dict[int, str] = {}
    local = threading.local()
    make_context = context_factory or (lambda: Context.create(cfg, log=print))

    def db():
        return dbmod.connect(db_path)

    def render_context():
        if not hasattr(local, "ctx"):
            local.ctx = make_context()
        return local.ctx

    # ---- security: every page and API call needs the token -------------------
    @app.middleware("http")
    async def require_token(request: Request, call_next):
        if request.url.path.startswith("/static/"):
            return await call_next(request)
        given = (request.query_params.get("token") or request.cookies.get("cs_token")
                 or request.headers.get("x-token") or "")
        if not secrets.compare_digest(given, token):
            return HTMLResponse("<h3>Locked</h3><p>Open the dashboard link printed in the terminal "
                                "(it contains the access token).</p>", status_code=401)
        response = await call_next(request)
        if request.query_params.get("token"):
            response.set_cookie("cs_token", token, max_age=30 * 86400, httponly=True, samesite="lax")
        return response

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text(encoding="utf-8")

    # ---- helpers ----------------------------------------------------------------
    def review_call(fn, *args):
        """Runs a shared review action; its rule violations become HTTP errors."""
        try:
            return fn(*args)
        except review.ReviewError as e:
            raise HTTPException(404 if e.not_found else 400, str(e))

    def clip_row(conn, clip_id: int):
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "clip not found")
        return row

    def clip_json(conn, row) -> dict:
        plan = dbmod.loads(row["plan"], {}) or {}
        qa = dbmod.loads(row["qa"], {}) or {}
        moment = conn.execute(
            "SELECT m.*, s.channel, s.platform FROM moments m LEFT JOIN streams s ON s.id = m.stream_id "
            "WHERE m.id = ?", (row["moment_id"],)).fetchone()
        campaign = briefs.get(conn, row["campaign_id"])
        failed = []
        if qa:
            failed = [n for part in ("technical", "originality") for n, c in qa.get(part, {}).get("checks", {}).items()
                      if not c["ok"]] + qa.get("campaign", [])
        posts = [dict(p) for p in conn.execute("SELECT platform, url, posted_at FROM posts WHERE clip_id = ?",
                                               (row["id"],))]
        return {
            "id": row["id"], "status": row["status"], "version": row["version"] or 1,
            "duration": round(row["duration"] or 0, 1), "language": row["language"],
            "hook": row["hook"], "hooks": dbmod.loads(row["hooks"], []) or [], "hook_index": plan.get("hook_index", 0),
            "title": row["title"], "metadata": dbmod.loads(row["metadata"], {}) or {},
            "virality": moment["virality"] if moment else None, "cheap_score": moment["cheap_score"] if moment else None,
            "moment_type": moment["moment_type"] if moment else "", "why": moment["why"] if moment else "",
            "channel": moment["channel"] if moment else "", "platform": moment["platform"] if moment else "",
            "qa_passed": bool(qa.get("passed")), "qa_failed": failed,
            "layout": plan.get("layout"), "voice": bool(plan.get("voice_path")), "memes": plan.get("memes", True),
            "style": plan.get("style") or (cfg.get("styles.account_sets", {}) or {}).get(row["language"], "bold"),
            "facecam": bool(plan.get("facecam")), "can_fix": "source_words" in plan,
            "campaign": campaign.as_dict() if campaign else None,
            "platforms": dbmod.loads(row["platforms"], []) or [], "has_export": bool(row["export_path"]),
            "reject_reason": row["reject_reason"], "posts": posts, "error": fix_errors.get(row["id"], ""),
            "critic": critic_json(row),
            "created_at": row["created_at"], "approved_at": row["approved_at"],
        }

    def critic_json(row) -> dict | None:
        data = dbmod.loads(row["critic"], None)
        if not data:
            return None
        if "skipped" in data:
            return {"skipped": data["skipped"]}
        last = (data.get("attempts") or [{}])[-1]
        return {"overall": data.get("overall"), "scores": last.get("scores", {}), "summary": last.get("summary", ""),
                "issues": last.get("issues", []), "re_edited": len(data.get("attempts") or []) > 1}

    def midnight() -> float:
        now = time.localtime()
        return time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))

    # ---- summary / health ---------------------------------------------------------
    @app.get("/api/summary")
    def summary():
        conn = db()
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM clips GROUP BY status").fetchall())
        approved_today = dict(conn.execute(
            "SELECT language, COUNT(*) FROM clips WHERE approved_at >= ? GROUP BY language", (midnight(),)).fetchall())
        health = read_health()
        from ..maintenance import disk_free_gb
        due = conn.execute("SELECT COUNT(*) FROM posts WHERE status = 'scheduled' AND scheduled_at <= ?",
                           (time.time(),)).fetchone()[0]
        paused = conn.execute("SELECT COUNT(*) FROM accounts WHERE paused = 1").fetchone()[0]
        return {"counts": counts, "approved_today": approved_today, "due_posts": due, "paused_accounts": paused,
                "disk_free_gb": disk_free_gb(cfg), "disk_min_gb": float(cfg.get("watch.min_free_gb", 3)),
                "max_upload_gb": float(cfg.get("create.max_upload_gb", 4)),
                "daily_cap": int(cfg.get("publish.daily_cap", 3)),
                "spend_today_usd": round(dbmod.spend_today_usd(conn), 4),
                "spend_cap_usd": float(cfg.get("llm.daily_cap_usd", 0) or 0),
                "watcher_running": health["running"], "streams": len(health.get("streams", [])),
                "platforms": list(cfg.get("publish.platforms", list(PLATFORMS))),
                "styles": list((cfg.get("styles.presets", {}) or {}).keys()),
                "all_platforms": list(PLATFORMS), "reject_reasons": REJECT_REASONS,
                "languages": ["en", "hinglish"]}

    def read_health() -> dict:
        import json
        path = cfg.path("paths.health", "data/health.json")
        if not path.exists():
            return {"running": False, "streams": []}
        data = json.loads(path.read_text())
        data["running"] = time.time() - float(data.get("updated", 0)) < 30
        return data

    @app.get("/api/health")
    def health():
        conn = db()
        data = read_health()
        data["inputs"] = [dict(r) for r in conn.execute(
            "SELECT id, url, kind, language, status, note, created_at FROM inputs ORDER BY id DESC LIMIT 20")]
        return data

    # ---- clips ----------------------------------------------------------------------
    @app.get("/api/clips")
    def list_clips(status: str = "review", limit: int = 100):
        conn = db()
        statuses = {"review": ("review", "rendering", "failed_qa"), "approved": ("approved", "posted"),
                    "rejected": ("rejected",), "dropped": ("dropped", "blocked")}.get(status, (status,))
        marks = ",".join("?" for _ in statuses)
        order = "approved_at DESC" if status == "approved" else "id DESC"
        rows = conn.execute(f"SELECT * FROM clips WHERE status IN ({marks}) ORDER BY {order} LIMIT ?",
                            (*statuses, limit)).fetchall()
        return [clip_json(conn, r) for r in rows]

    @app.get("/api/clips/{clip_id}")
    def get_clip(clip_id: int):
        conn = db()
        return clip_json(conn, clip_row(conn, clip_id))

    @app.get("/api/clips/{clip_id}/video")
    def video(clip_id: int):
        row = clip_row(db(), clip_id)
        if not row["path"] or not Path(row["path"]).exists():
            raise HTTPException(404, "video file missing")
        return FileResponse(row["path"], media_type="video/mp4")      # supports range requests (phones need them)

    @app.get("/api/clips/{clip_id}/texts")
    def texts(clip_id: int, platforms: str = ""):
        conn = db()
        row = clip_row(conn, clip_id)
        chosen = [p for p in platforms.split(",") if p] or dbmod.loads(row["platforms"], []) or \
            list(cfg.get("publish.platforms", list(PLATFORMS)))
        return review.build_texts(conn, cfg, row, chosen)

    @app.post("/api/clips/{clip_id}/approve")
    def approve(clip_id: int, body: ApproveBody):
        return review_call(review.approve_clip, db(), cfg, clip_id, body.platforms)

    @app.post("/api/clips/{clip_id}/reject")
    def reject(clip_id: int, body: RejectBody):
        review_call(review.reject_clip, db(), clip_id, body.reason)
        return {"ok": True}

    @app.post("/api/clips/{clip_id}/restore")
    def restore(clip_id: int):
        """Overrules the AI critic: a dropped clip goes back to the review queue.
        Clips blocked by the safety check stay blocked."""
        conn = db()
        row = clip_row(conn, clip_id)
        if row["status"] == "blocked":
            raise HTTPException(400, "blocked by the safety check - this clip cannot be posted")
        if row["status"] != "dropped":
            raise HTTPException(400, "only clips the critic dropped can be sent back to review")
        dbmod.update(conn, "clips", clip_id, status="review", reject_reason=None)
        return {"ok": True}

    @app.post("/api/clips/{clip_id}/fix")
    def fix(clip_id: int, body: FixBody):
        conn = db()
        row = clip_row(conn, clip_id)
        if row["status"] == "rendering":
            raise HTTPException(409, "this clip is already re-rendering")
        if row["status"] not in ("review", "failed_qa"):
            raise HTTPException(400, "only clips waiting for review can be changed")
        previous = row["status"]
        dbmod.update(conn, "clips", clip_id, status="rendering")
        fix_errors.pop(clip_id, None)

        def job():
            ctx = render_context()
            try:
                apply_fix(ctx, clip_id, body.hook_index, body.voice, body.trim_start, body.trim_end, body.layout,
                          body.memes, body.style)
            except Exception as e:                      # FixError, ffmpeg failure, ...
                fix_errors[clip_id] = str(e) if isinstance(e, FixError) else f"re-render failed: {e}"[:300]
                dbmod.update(ctx.conn, "clips", clip_id, status=previous)

        renderer.submit(job)
        return {"ok": True, "status": "rendering"}

    @app.get("/api/clips/{clip_id}/export")
    def export(clip_id: int):
        row = clip_row(db(), clip_id)
        if not row["export_path"] or not Path(row["export_path"]).exists():
            raise HTTPException(404, "no export pack yet - approve the clip first")
        return FileResponse(row["export_path"], media_type="application/zip", filename=Path(row["export_path"]).name)

    # ---- post queue ---------------------------------------------------------------
    def post_json(conn, row) -> dict:
        clip = conn.execute("SELECT * FROM clips WHERE id = ?", (row["clip_id"],)).fetchone()
        account = conn.execute("SELECT handle FROM accounts WHERE id = ?", (row["account_id"],)).fetchone() \
            if row["account_id"] else None
        texts = (dbmod.loads(clip["metadata"], {}) or {}).get("texts", {}) if clip else {}
        return {"id": row["id"], "platform": row["platform"], "status": row["status"],
                "scheduled_at": row["scheduled_at"], "posted_at": row["posted_at"], "url": row["url"],
                "due": bool(row["scheduled_at"] and row["scheduled_at"] <= time.time() and row["status"] == "scheduled"),
                "account": account["handle"] if account else None, "error": row["error"],
                "auto": not row["error"] and (
                    (row["platform"] == "youtube" and cfg.get("publish.youtube.mode", "export") == "api"
                     and bool(cfg.get("publish.youtube.audited", False)))
                    or (row["platform"] == "instagram" and cfg.get("publish.instagram.mode", "export") == "api")),
                "delivery": row["delivery"],
                "clip": {"id": clip["id"], "version": clip["version"] or 1, "language": clip["language"],
                         "duration": round(clip["duration"] or 0, 1), "hook": clip["hook"],
                         "has_export": bool(clip["export_path"])} if clip else None,
                "text": texts.get(row["platform"], {})}

    @app.get("/api/posts")
    def list_posts(status: str = "queue", limit: int = 100):
        conn = db()
        if status == "queue":
            rows = conn.execute("SELECT * FROM posts WHERE status IN ('scheduled', 'held') "
                                "ORDER BY status = 'held', scheduled_at LIMIT ?", (limit,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM posts WHERE status IN ('posted', 'skipped') "
                                "ORDER BY COALESCE(posted_at, scheduled_at) DESC LIMIT ?", (limit,)).fetchall()
        return [post_json(conn, r) for r in rows]

    @app.post("/api/posts/{post_id}/posted")
    def mark_posted(post_id: int, body: PostedBody):
        review_call(review.mark_posted, db(), post_id, body.url)
        return {"ok": True}

    @app.post("/api/posts/{post_id}/skip")
    def skip_post(post_id: int):
        review_call(review.skip_post, db(), post_id)
        return {"ok": True}

    # ---- stats + insights -------------------------------------------------------------
    @app.get("/api/stats/posts")
    def stats_posts(days: int = 30):
        conn = db()
        rows = conn.execute(
            "SELECT p.*, c.hook, c.language, c.version FROM posts p JOIN clips c ON c.id = p.clip_id "
            "WHERE p.status = 'posted' AND COALESCE(p.posted_at, p.scheduled_at) >= ? "
            "ORDER BY COALESCE(p.posted_at, p.scheduled_at) DESC", (time.time() - days * 86400,)).fetchall()
        fields = ("views", "viewed_vs_swiped", "avg_pct_viewed", "hold_3s", "completion", "likes", "comments",
                  "shares", "earnings")
        return [{"id": r["id"], "clip_id": r["clip_id"], "platform": r["platform"], "url": r["url"],
                 "posted_at": r["posted_at"], "hook": r["hook"], "language": r["language"],
                 "stats_at": r["stats_at"], **{f: r[f] for f in fields}} for r in rows]

    @app.post("/api/stats/posts/{post_id}")
    def save_stats(post_id: int, body: StatsBody):
        conn = db()
        if not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
            raise HTTPException(404, "post not found")
        values = body.model_dump()
        for name in ("viewed_vs_swiped", "avg_pct_viewed", "hold_3s", "completion"):
            if values[name] is not None and not 0 <= values[name] <= 100:
                raise HTTPException(400, f"{name.replace('_', ' ')} must be a percentage between 0 and 100")
        for name in ("views", "likes", "comments", "shares", "earnings"):
            if values[name] is not None and values[name] < 0:
                raise HTTPException(400, f"{name} cannot be negative")
        dbmod.update(conn, "posts", post_id, stats_at=time.time(), **values)
        return {"ok": True}

    @app.get("/api/doctor")
    def doctor():
        from ..doctor import run_checks
        return run_checks(cfg, db(), network=True)

    @app.get("/api/insights")
    def insights(days: int = 30):
        from ..analytics.learn import suggest
        from ..analytics.report import build_report
        conn = db()
        return {"report": build_report(conn, days), "suggestions": suggest(cfg, conn)}

    @app.post("/api/insights/apply")
    def apply_insights():
        from ..analytics.learn import apply, suggest
        changes = [s for s in suggest(cfg, db()) if s["key"]]
        if not changes:
            raise HTTPException(400, "nothing to apply yet - enter more stats first")
        path = apply(cfg, changes)
        return {"ok": True, "applied": len(changes), "file": str(path)}

    # ---- accounts -------------------------------------------------------------------
    @app.get("/api/accounts")
    def list_accounts():
        conn = db()
        out = []
        for a in scheduler.accounts(conn):
            waiting = conn.execute("SELECT COUNT(*) FROM posts WHERE account_id = ? AND status IN ('scheduled','held')",
                                   (a.id,)).fetchone()[0]
            out.append({"id": a.id, "platform": a.platform, "language": a.language, "handle": a.handle,
                        "paused": a.paused, "pause_reason": a.pause_reason, "warmup_until": a.warmup_until,
                        "warming_up": a.warming_up(time.time()), "daily_cap": scheduler.daily_cap(cfg, a, time.time()),
                        "waiting_posts": waiting})
        return out

    @app.post("/api/accounts")
    def add_account(body: AccountBody):
        try:
            account_id = scheduler.add_account(db(), cfg, body.platform, body.language, body.handle, body.new_account)
        except scheduler.ScheduleError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "id": account_id}

    @app.post("/api/accounts/{account_id}/pause")
    def pause_account(account_id: int, body: PauseBody):
        conn = db()
        if not conn.execute("SELECT 1 FROM accounts WHERE id = ?", (account_id,)).fetchone():
            raise HTTPException(404, "account not found")
        scheduler.set_paused(conn, cfg, account_id, True, body.reason)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/resume")
    def resume_account(account_id: int):
        conn = db()
        if not conn.execute("SELECT 1 FROM accounts WHERE id = ?", (account_id,)).fetchone():
            raise HTTPException(404, "account not found")
        try:
            scheduler.set_paused(conn, cfg, account_id, False)
        except scheduler.ScheduleError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    # ---- create clips: upload a file or paste a link ------------------------------
    def job_options(language: str, finder: str, max_clips: int) -> tuple[str, str, int]:
        if language not in ("en", "hinglish"):
            raise HTTPException(400, "language must be en or hinglish")
        if finder not in ("auto", "transcript", "spikes"):
            raise HTTPException(400, "unknown moment finder")
        return language, finder, max(1, min(int(max_clips), 20))

    def wake_runner():
        if app.state.job_runner:
            app.state.job_runner.wake.set()

    @app.post("/api/jobs/upload")
    async def upload_job(file: UploadFile = File(...), language: str = Form("en"), finder: str = Form("auto"),
                         max_clips: int = Form(5)):
        from ..jobs import VIDEO_EXTENSIONS, create_job
        language, finder, max_clips = job_options(language, finder, max_clips)
        name = Path(file.filename or "video.mp4").name
        ext = Path(name).suffix.lower()
        if ext not in VIDEO_EXTENSIONS:
            raise HTTPException(400, f"upload a video file ({', '.join(sorted(VIDEO_EXTENSIONS))})")
        folder = cfg.path("paths.uploads", "data/uploads")
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{int(time.time())}_{secrets.token_hex(4)}{ext}"
        limit = float(cfg.get("create.max_upload_gb", 4)) * 1e9
        size = 0
        with open(dest, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(400, f"file is bigger than {cfg.get('create.max_upload_gb', 4)} GB")
                out.write(chunk)
        job = create_job(db(), "upload", str(dest), name, language, finder, max_clips)
        wake_runner()
        return {"ok": True, "job": job}

    @app.post("/api/jobs/link")
    def link_job(body: LinkJobBody):
        from ..jobs import submit_link
        language, finder, max_clips = job_options(body.language, body.finder, body.max_clips)
        if "." not in body.url:
            raise HTTPException(400, "paste a full video or stream link")
        try:
            start, end = parse_clock(body.start), parse_clock(body.end)
        except ValueError:
            raise HTTPException(400, "times look like 1:02:03")
        result = submit_link(db(), body.url, language, finder, max_clips, start, end)
        wake_runner()
        result["watcher_running"] = read_health()["running"]
        return result

    @app.get("/api/jobs")
    def list_jobs(limit: int = 20):
        from ..jobs import job_json
        conn = db()
        return [job_json(conn, r) for r in conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    @app.get("/api/clips/{clip_id}/download")
    def download_clip(clip_id: int):
        row = clip_row(db(), clip_id)
        if not row["path"] or not Path(row["path"]).exists():
            raise HTTPException(404, "video file missing")
        return FileResponse(row["path"], media_type="video/mp4", filename=f"clip-{clip_id}.mp4")

    @app.get("/api/jobs/{job_id}/zip")
    def job_zip(job_id: int):
        import zipfile
        conn = db()
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "job not found")
        paths = []
        for clip_id in dbmod.loads(row["clip_ids"], []) or []:
            clip = conn.execute("SELECT path FROM clips WHERE id = ?", (clip_id,)).fetchone()
            if clip and clip["path"] and Path(clip["path"]).exists():
                paths.append(clip["path"])
        if not paths:
            raise HTTPException(404, "this job has no clips to download")
        out = cfg.path("paths.work", "data/work") / f"job_{job_id}.zip"
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as z:
            for i, path in enumerate(paths, 1):
                z.write(path, f"clip-{i}.mp4")
        return FileResponse(out, media_type="application/zip", filename=f"clips-job-{job_id}.zip")

    # ---- links + campaigns --------------------------------------------------------
    @app.post("/api/inputs")
    def add_input(body: InputBody):
        parsed = parse_url(body.url)
        if parsed.platform == "other" and parsed.kind == "unknown" and "." not in body.url:
            raise HTTPException(400, "that does not look like a link")
        try:
            start, end = parse_clock(body.start), parse_clock(body.end)
        except ValueError:
            raise HTTPException(400, "times look like 1:02:03")
        conn = db()
        dbmod.insert(conn, "inputs", url=parsed.url, platform=parsed.platform, kind=parsed.kind,
                     channel=parsed.channel, language=body.language, start=start, end=end)
        running = read_health()["running"]
        return {"ok": True, "kind": parsed.kind, "platform": parsed.platform, "watcher_running": running}

    @app.get("/api/campaigns")
    def campaigns():
        return [c.as_dict() for c in briefs.all_campaigns(db())]

    @app.post("/api/campaigns")
    def add_campaign(body: CampaignBody):
        if not body.name.strip():
            raise HTTPException(400, "give the campaign a name")
        campaign = briefs.Campaign(**body.model_dump())
        campaign.allowed_platforms = [p for p in campaign.allowed_platforms if p in PLATFORMS]
        return {"ok": True, "id": briefs.create(db(), campaign)}

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app


def serve(cfg: Config, host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    host = host or cfg.get("dashboard.host", "0.0.0.0")
    port = int(port or cfg.get("dashboard.port", 8765))
    app = create_app(cfg)
    token = get_token(cfg)
    print(f"\n  Dashboard on this computer:  http://127.0.0.1:{port}/?token={token}")
    if host == "0.0.0.0":
        print(f"  On your phone (same Wi-Fi):  http://{lan_address()}:{port}/?token={token}\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")
