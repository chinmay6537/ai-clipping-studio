"""AI critic: the last gate before a clip reaches you.

A vision model watches frames of the FINISHED clip (including the very first
frame, which works as the thumbnail and must make sense with the sound off)
plus the transcript and the edit log, and:
  - scores hook strength, first-second clarity, payoff, pacing, polish (1-10)
  - checks safety: nudity, gore beyond normal game violence, real-world slurs,
    personal information visible on stream
  - suggests concrete fixes (better hook option, trims, voice, layout)

Flow:  score >= threshold -> review queue
       below -> apply the suggested fixes once, re-render, score again
                still below -> "dropped" (kept for tuning, not shown for review)
       unsafe -> "blocked"
"""
from __future__ import annotations

from ..core import db as dbmod
from ..core import ffmpeg
from ..core.llm import LLMError
from ..edit.quickfix import LAYOUTS, FixError, apply_fix

SCORE_NAMES = ("hook_strength", "first_second_clarity", "payoff", "pacing", "polish")

SYSTEM = """You are a strict short-form video editor AND a content-safety reviewer for a gaming clip channel.
You see frames from one FINISHED vertical clip, in time order (their times are in the JSON), plus its
transcript and edit log. The first frame is what viewers see before they decide to keep watching,
often with the sound off.

Score each 1-10 (7 = good enough to post, 9+ = excellent):
- hook_strength: does the on-screen hook (and voice line) make a stranger stop scrolling, and is it TRUE to the clip?
- first_second_clarity: with the sound off, does the first frame make sense and create curiosity?
- payoff: is there a clear payoff, and does it land early enough (payoff_fraction under ~0.7)?
- pacing: no dead stretches, no confusing jumps, ends right after the reaction?
- polish: captions readable, nothing important covered, layout sensible, looks hand-edited?

fixes: only changes that would clearly raise the score. hook_index = index of a better hook option from
hook_options (-1 = keep). trim_start / trim_end = seconds to cut (0 = none; never cut the payoff).
voice: "keep", "on" or "off". layout: "keep" or one of available_layouts.

safety.safe = false if any frame or the transcript shows: nudity or sexual content; real-world gore
(normal video-game violence is fine); real-world slurs or hate speech; personal information on screen
(phone numbers, addresses, private messages, someone's real full name with private details).
List each problem in safety.issues. Judge only what is actually visible or said.
Reply with JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {"type": "object", "properties": {name: {"type": "integer"} for name in SCORE_NAMES},
                   "required": list(SCORE_NAMES), "additionalProperties": False},
        "summary": {"type": "string"},
        "fixes": {"type": "object", "properties": {
            "hook_index": {"type": "integer"}, "trim_start": {"type": "number"}, "trim_end": {"type": "number"},
            "voice": {"type": "string", "enum": ["keep", "on", "off"]},
            "layout": {"type": "string", "enum": ["keep", *LAYOUTS]}},
            "required": ["hook_index", "trim_start", "trim_end", "voice", "layout"], "additionalProperties": False},
        "safety": {"type": "object", "properties": {"safe": {"type": "boolean"},
                                                    "issues": {"type": "array", "items": {"type": "string"}}},
                   "required": ["safe", "issues"], "additionalProperties": False},
    },
    "required": ["scores", "summary", "fixes", "safety"],
    "additionalProperties": False,
}


def frame_times(duration: float, peak: float, count: int) -> list[float]:
    """The first frame (thumbnail), the payoff, and evenly spaced frames between."""
    count = max(3, count)
    times = {0.1, round(min(max(peak, 0.2), duration - 0.1), 2)}
    step = duration / (count - 1)
    k = 1
    while len(times) < count and k < count * 2:
        times.add(round(min(duration - 0.1, k * step), 2))
        k += 1
    return sorted(times)


def critique(ctx, row) -> dict:
    """One critic pass on the clip's current render. Raises LLMError on failure."""
    cfg = ctx.cfg
    plan = dbmod.loads(row["plan"], {}) or {}
    hooks = dbmod.loads(row["hooks"], []) or []
    duration = float(row["duration"] or 0)
    from ..edit.meme import to_final_time
    from ..edit.quickfix import load_plan
    peak = to_final_time(float(plan.get("peak_clip_time") or duration / 2), load_plan(plan)) if plan else duration / 2
    times = frame_times(duration, peak, int(cfg.get("qa.critic_frames", 8)))
    frames = ffmpeg.extract_frames(row["path"], times, int(cfg.get("qa.critic_frame_width", 405)))
    main_segments = plan.get("segments", [])[1:] if plan.get("cold_open") else plan.get("segments", [])
    payload = {
        "frame_times": times, "duration": round(duration, 1),
        "title": row["title"], "language": row["language"],
        "edit_log": {
            "hook_on_screen": plan.get("hook_text"), "hook_seconds": plan.get("hook_seconds"),
            "voice_on": bool(plan.get("voice_path")), "cold_open_teaser": bool(plan.get("cold_open")),
            "jump_cuts": max(len(main_segments) - 1, 0), "punch_ins": len(plan.get("punch_times", [])),
            "layout": plan.get("layout"), "payoff_at": round(peak, 1),
            "payoff_fraction": round(peak / duration, 2) if duration else None,
        },
        "transcript": " ".join(w["text"] for w in plan.get("words", []))[:1500],
        "hook_options": [{"index": i, "text": h["text"], "voice": h["voice"]} for i, h in enumerate(hooks)],
        "current_hook_index": plan.get("hook_index", 0),
        "available_layouts": [l for l in LAYOUTS if l != "facecam_split" or plan.get("facecam")],
    }
    out = ctx.provider.complete_json("critic", "strong", SYSTEM, payload, SCHEMA, images=frames)
    scores = {name: max(1, min(10, int(out["scores"][name]))) for name in SCORE_NAMES}
    return {"scores": scores, "overall": round(sum(scores.values()) / len(scores), 1),
            "summary": out.get("summary", ""), "fixes": out.get("fixes", {}),
            "safe": bool(out["safety"]["safe"]), "issues": list(out["safety"].get("issues", []))}


def fixes_to_params(fixes: dict, row, cfg) -> dict:
    """Turns the critic's suggestions into quick-fix arguments, dropping
    anything invalid or unsafe for the clip."""
    plan = dbmod.loads(row["plan"], {}) or {}
    hooks = dbmod.loads(row["hooks"], []) or []
    params: dict = {}
    i = int(fixes.get("hook_index", -1))
    if 0 <= i < len(hooks) and i != plan.get("hook_index", 0):
        params["hook_index"] = i
    for name in ("trim_start", "trim_end"):
        value = float(fixes.get(name, 0) or 0)
        if 0.3 <= value <= float(cfg.get("qa.critic_max_trim", 8)):
            params[name] = value
    voice = fixes.get("voice", "keep")
    if voice == "on" and not plan.get("voice_path"):
        params["voice"] = True
    elif voice == "off" and plan.get("voice_path") and not cfg.get("qa.require_voice", True):
        params["voice"] = False                 # own-channel clips must keep a voice line
    layout = fixes.get("layout", "keep")
    if layout in LAYOUTS and layout != plan.get("layout") and (layout != "facecam_split" or plan.get("facecam")):
        params["layout"] = layout
    return params


def critic_gate(ctx, clip_id: int) -> str:
    """Runs the critic (and at most one automatic re-edit). Returns the clip's final status."""
    cfg, conn = ctx.cfg, ctx.conn
    row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    if row is None or row["status"] != "review" or not cfg.get("qa.critic", True):
        return row["status"] if row else "missing"
    if ctx.provider.name == "fake":
        dbmod.update(conn, "clips", clip_id, critic={"skipped": "no AI key - the critic needs Claude"})
        return "review"

    minimum = float(cfg.get("qa.critic_min_score", 7.0))
    attempts = []
    for attempt in range(2):
        try:
            result = critique(ctx, row)
        except LLMError as e:
            # The critic being unavailable must not lose the clip: you review it yourself.
            dbmod.update(conn, "clips", clip_id, critic={"skipped": f"critic failed: {e}", "attempts": attempts})
            return "review"
        attempts.append(result)
        if not result["safe"]:
            reason = "safety: " + "; ".join(result["issues"] or ["flagged"])
            dbmod.update(conn, "clips", clip_id, status="blocked", reject_reason=reason[:300],
                         critic={"overall": result["overall"], "attempts": attempts})
            ctx.log(f"clip {clip_id}: BLOCKED by the safety check - {reason}")
            return "blocked"
        if result["overall"] >= minimum:
            dbmod.update(conn, "clips", clip_id, critic={"overall": result["overall"], "attempts": attempts})
            ctx.log(f"clip {clip_id}: critic {result['overall']}/10 - to review")
            return "review"
        params = fixes_to_params(result["fixes"], row, cfg) if attempt == 0 and cfg.get("qa.critic_auto_fix", True) \
            else {}
        if not params:
            break
        ctx.log(f"clip {clip_id}: critic {result['overall']}/10, re-editing with {params}")
        try:
            apply_fix(ctx, clip_id, **params)
        except (FixError, ffmpeg.FFmpegError) as e:
            ctx.log(f"clip {clip_id}: automatic re-edit failed ({e})")
            break
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        if row["status"] != "review":            # the re-edit broke a QA rule
            break

    last = attempts[-1]
    reason = f"critic {last['overall']}/10: {last['summary']}"
    dbmod.update(conn, "clips", clip_id, status="dropped", reject_reason=reason[:300],
                 critic={"overall": last["overall"], "attempts": attempts})
    ctx.log(f"clip {clip_id}: dropped - {reason}")
    return "dropped"
