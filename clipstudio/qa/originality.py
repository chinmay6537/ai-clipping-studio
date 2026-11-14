"""Originality checklist: a clip must clearly NOT be a raw re-upload.

Platforms demonetise or stop recommending channels that repost other
people's footage without real added value, so every clip has to carry a
hook, captions, real edits, a story cut, a credit and (on own channels)
a voice line. A clip that fails goes back for a re-edit or is dropped.
"""
from __future__ import annotations

from ..core.config import Config
from ..core.models import ClipPlan


def edit_events(plan: ClipPlan) -> int:
    """Counts visible edits: punch-ins, jump cuts, the cold open, the hook and meme edits."""
    from ..edit.meme import count_events

    main_segments = len(plan.segments) - (1 if plan.cold_open else 0)
    return (len(plan.punch_times) + max(main_segments - 1, 0)
            + (1 if plan.cold_open else 0) + (1 if plan.hook_text else 0) + count_events(plan))


def check_originality(plan: ClipPlan, cfg: Config, raw_window: tuple[float, float],
                      had_speech: bool, own_channel: bool = True) -> dict:
    """Returns {"passed": bool, "checks": {name: {"ok": bool, "value": ...}}}.

    raw_window  the untouched candidate window (start, end) for comparison
    had_speech  whether the source had any spoken words to caption
    """
    events = edit_events(plan)
    main = plan.segments[1:] if plan.cold_open else plan.segments
    is_raw = (len(main) == 1 and not plan.cold_open
              and abs(main[0].start - raw_window[0]) < 0.05 and abs(main[0].end - raw_window[1]) < 0.05)
    checks = {
        "hook_present": {"ok": bool(plan.hook_text), "value": plan.hook_text},
        # A scream-only moment has nothing to caption; that is fine.
        "captions_present": {"ok": bool(plan.words) or not had_speech, "value": len(plan.words)},
        "edit_events": {"ok": events >= int(cfg.get("qa.min_edit_events", 3)), "value": events},
        "story_cut": {"ok": not is_raw, "value": "cut" if not is_raw else "raw window"},
        "credit_present": {"ok": bool(plan.credit), "value": plan.credit},
    }
    if own_channel and cfg.get("qa.require_voice", True):
        checks["voice_present"] = {"ok": plan.voice_path is not None, "value": round(plan.voice_seconds, 2)}
    return {"passed": all(c["ok"] for c in checks.values()), "checks": checks}
