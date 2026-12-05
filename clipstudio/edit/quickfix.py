"""Quick fixes from the review dashboard: swap the hook, voice on/off, trim,
change layout - then a fast re-render of just that clip.

Every clip stores its full edit plan (segments in stream time, the words in
stream time, the peak, the hook options), so a fix never re-runs detection
or AI selection: it edits the plan and renders again (~10-20 s).
"""
from __future__ import annotations

from pathlib import Path

from ..campaigns import briefs
from ..core import db as dbmod
from ..core.models import ClipPlan, Segment, Word
from ..hooks import engine as hook_engine
from ..story.cut import retime_words, source_to_clip_time, trim_back, trim_front
from . import meme, voiceover
from .layout import valid_box
from .render import render_clip
from .style import style_overrides
from .tracking import clip_focus_path

LAYOUTS = ("blur_fill", "focus", "center_crop", "facecam_split")
MIN_SECONDS_AFTER_TRIM = 5.0


class FixError(ValueError):
    """A fix that cannot be applied (shown to you in the dashboard)."""


def load_plan(plan_json: dict) -> ClipPlan:
    fields = {k: v for k, v in plan_json.items() if k in ClipPlan.__dataclass_fields__}
    fields["segments"] = [Segment(**s) for s in fields.get("segments", [])]
    fields["words"] = [Word(**w) for w in fields.get("words", [])]
    return ClipPlan(**fields)


def apply_fix(ctx, clip_id: int, hook_index: int | None = None, voice: bool | None = None,
              trim_start: float = 0.0, trim_end: float = 0.0, layout: str | None = None,
              memes: bool | None = None, style: str | None = None) -> dict:
    """Applies the fixes, re-renders, re-runs QA and updates the clip. Returns the new clip row as a dict."""
    from ..pipeline import failed_checks, plan_punches, plan_to_json, run_qa   # avoid an import cycle

    conn = ctx.conn
    row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    if row is None:
        raise FixError(f"clip {clip_id} does not exist")
    data = dbmod.loads(row["plan"], {}) or {}
    if "source_words" not in data:
        raise FixError("this clip was made before quick fixes existed - it cannot be re-rendered")
    plan = load_plan(data)
    campaign = briefs.get(conn, row["campaign_id"])
    cfg = ctx.cfg.with_overrides(briefs.length_overrides(campaign))
    if style:
        if style not in (cfg.get("styles.presets", {}) or {}):
            raise FixError(f"unknown caption style '{style}'")
        plan.style = style
    cfg = cfg.with_overrides(style_overrides(cfg, plan.language, clip_id, plan.style))   # same look unless changed
    source_words = [Word(**w) for w in data["source_words"]]
    peak = float(data["peak_source"])
    hooks = dbmod.loads(row["hooks"], []) or []
    work_dir = cfg.path("paths.work", "data/work") / f"clip_{clip_id:05d}"
    version = int(row["version"] or 1) + 1

    # ---- trim ---------------------------------------------------------------
    if trim_start > 0 or trim_end > 0:
        teaser = plan.segments[0] if plan.cold_open else None
        main = plan.segments[1:] if plan.cold_open else list(plan.segments)
        if trim_start > 0:
            main = trim_front(main, trim_start, source_words)
        if trim_end > 0:
            main = trim_back(main, trim_end, source_words)
        if sum(s.duration for s in main) < MIN_SECONDS_AFTER_TRIM:
            raise FixError(f"that trim leaves less than {MIN_SECONDS_AFTER_TRIM:.0f} seconds")
        shift = teaser.duration if teaser else 0.0
        plan.segments = ([teaser] if teaser else []) + main
        plan.words = retime_words(source_words, main, shift)
        in_clip = source_to_clip_time(peak, main)
        plan.peak_clip_time = shift + (in_clip if in_clip is not None else 0.0)

    # ---- hook + voice ---------------------------------------------------------
    hook_changed = False
    if hook_index is not None:
        if not 0 <= hook_index < len(hooks):
            raise FixError("there is no hook with that number")
        hook = hooks[hook_index]
        hook_changed = hook["text"] != plan.hook_text
        plan.hook_text = hook["text"]
        data["hook_index"] = hook_index
        hook_engine.remember(conn, plan.language, hook_engine.Hook(**hook), clip_id)
    want_voice = (plan.voice_path is not None) if voice is None else voice
    if not want_voice:
        plan.voice_path, plan.voice_seconds = None, 0.0
    elif hook_changed or plan.voice_path is None or not Path(plan.voice_path).exists():
        current = hooks[data.get("hook_index", 0)] if hooks else None
        spoken = voiceover.synthesize(current["voice"], plan.language, cfg, work_dir) if current else None
        if spoken is None:
            raise FixError("could not make the voiceover (is the internet up?)")
        plan.voice_path, plan.voice_seconds = str(spoken[0]), spoken[1]
    plan.hook_seconds = min(float(cfg.get("hooks.max_seconds", 4.5)),
                            max(float(cfg.get("hooks.min_seconds", 2.5)), plan.voice_seconds + 0.5))

    # ---- layout ---------------------------------------------------------------
    if layout:
        if layout not in LAYOUTS:
            raise FixError(f"unknown layout '{layout}'")
        if layout == "facecam_split" and not valid_box(plan.facecam):
            raise FixError("no facecam was found on this channel, so the split layout is not available")
        plan.layout = layout

    # ---- render + QA ----------------------------------------------------------
    if memes is not None:
        plan.memes = memes
    plan.punch_times = plan_punches(cfg, plan)
    meme.plan_memes(cfg, plan, seed=clip_id, profile=getattr(ctx, "profile", None))   # trims move the payoff
    plan.focus_path = clip_focus_path(plan, plan.source) if plan.layout == "focus" else []
    old_path = Path(row["path"]) if row["path"] else None
    out_path = cfg.path("paths.clips", "out/clips") / f"clip_{clip_id:05d}_v{version}.mp4"
    render_clip(plan, out_path, cfg, work_dir)
    raw_window = tuple(data.get("raw_window", (0.0, 0.0)))
    qa = run_qa(cfg, plan, out_path, raw_window, bool(source_words), campaign)
    data.update(plan_to_json(plan))
    dbmod.update(conn, "clips", clip_id, path=str(out_path), plan=data, qa=qa, hook=plan.hook_text,
                 duration=plan.duration, version=version, status="review" if qa["passed"] else "failed_qa")
    if old_path and old_path != out_path and old_path.exists():
        old_path.unlink()                                   # the previous render is no longer needed
    ctx.log(f"clip {clip_id} re-rendered (v{version}): QA "
            f"{'passed' if qa['passed'] else 'FAILED: ' + ', '.join(failed_checks(qa))}")
    return dict(conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone())
