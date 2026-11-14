"""The offline pipeline: one video file (+ optional chat log) in, clips out.

    video -> detect -> AI select -> story cut -> render -> QA -> review queue

The live watcher (day 3) feeds the same stages from rolling stream buffers,
so everything here is shared between live streams, VODs and tests.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .core import db as dbmod
from .core import ffmpeg
from .core.config import Config, load_profile
from .core.llm import make_provider
from .core.models import ChatMessage, ClipPlan
from .core.transcribe import make_transcriber
from .detect import audio_spike, chat_spike, scorer, select
from .edit import punch_in, voiceover
from .edit.layout import choose_layout, facecam_for_channel
from .edit.render import render_clip
from .hooks import engine as hook_engine
from .qa.originality import check_originality
from .qa.technical import check_clip
from .story.cut import build_cut


def load_chat_log(path: str | Path | None) -> list[ChatMessage]:
    """Reads a chat log: one JSON object per line, e.g.
    {"t": 52.3, "user": "viewer1", "text": "NO WAY"}   (t = seconds into the video)"""
    if not path:
        return []
    messages = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            messages.append(ChatMessage(float(row["t"]), str(row["user"]), str(row["text"]),
                                        row.get("platform", "file")))
    return messages


def process_video(video: str | Path, cfg: Config, chat_log: str | Path | None = None,
                  words_file: str | Path | None = None, channel: str = "", platform: str = "file",
                  language: str = "en", log=print) -> list[dict]:
    """Runs the whole pipeline on one video. Returns one dict per finished clip."""
    video = str(video)
    profile = load_profile(cfg)
    conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
    provider = make_provider(cfg, conn)
    transcriber = make_transcriber(cfg, words_file)
    info = ffmpeg.probe(video)
    duration = info["duration"]
    stream_id = dbmod.insert(conn, "streams", platform=platform, channel=channel or Path(video).stem, url=video)

    # ---- 1. Detect: chat spikes + audio spikes -> candidate windows --------
    bucket = float(cfg.get("detect.bucket_seconds", 5))
    baseline = int(float(cfg.get("detect.baseline_seconds", 120)) // bucket)
    min_buckets = int(cfg.get("detect.min_baseline_buckets", 4))
    chat = load_chat_log(chat_log)
    moods, clip_calls = chat_spike.build_matchers(profile)
    buckets = chat_spike.bucket_chat(chat, bucket, duration, moods, clip_calls)
    chat_z = chat_spike.chat_scores(buckets, baseline, min_buckets,
                                    float(cfg.get("detect.chat.min_std", 1.0)),
                                    float(cfg.get("detect.chat.hype_bonus", 0.5)),
                                    float(cfg.get("detect.chat.clip_call_bonus", 1.5)))
    audio_z = audio_spike.audio_scores(audio_spike.loudness_series(video, bucket), baseline, min_buckets,
                                       float(cfg.get("detect.audio.min_std_db", 2.0)))
    scores = scorer.combine(chat_z, audio_z, None, cfg)
    candidates = scorer.find_candidates(scores, chat_z, audio_z, buckets, duration, cfg)
    log(f"detect: {len(candidates)} candidate window(s) in {duration:.0f}s of video (AI provider: {provider.name})")
    for cand in candidates:
        cand.db_id = dbmod.insert(conn, "moments", stream_id=stream_id, start=cand.start, end=cand.end,
                                  peak=cand.peak, score=cand.score, signals=cand.signals)
    if not candidates:
        return []

    # ---- 2. Transcribe only the candidate windows (keeps cost near zero) ---
    words_for = {i: transcriber.transcribe(video, max(0.0, c.start - 5), min(duration, c.end + 2))
                 for i, c in enumerate(candidates)}

    # ---- 3. Two-pass AI selection ------------------------------------------
    shortlist = select.cheap_pass(candidates, words_for, chat, provider, cfg, profile)
    indexes = {id(c): i for i, c in enumerate(candidates)}
    kept = select.strong_pass(shortlist, indexes, words_for, chat, video, provider, cfg, profile)
    for cand in candidates:
        status = "kept" if cand in kept else "shortlisted" if cand in shortlist else "rejected"
        dbmod.update(conn, "moments", cand.db_id, cheap_score=cand.cheap_score, virality=cand.virality,
                     moment_type=cand.moment_type, why=cand.why, status=status)
    log(f"select: {len(shortlist)} shortlisted, {len(kept)} kept")

    # ---- 4. Per clip: story cut -> hook -> voice -> edit plan -> render -> QA -----
    results = []
    clips_dir = cfg.path("paths.clips", "out/clips")
    work_root = cfg.path("paths.work", "data/work")
    credit = f"twitch.tv/{channel}" if channel and platform == "twitch" else channel
    for cand in kept:
        raw_window = (cand.start, cand.end)
        words = words_for[indexes[id(cand)]]
        cut = build_cut(cand.start, cand.end, cand.peak, words, cfg)
        facecam = facecam_for_channel(conn, channel, video, cand.peak, provider, cfg)
        plan = ClipPlan(source=video, segments=cut["segments"], words=cut["words"],
                        peak_clip_time=cut["peak_clip_time"], cold_open=cut["cold_open"], credit=credit,
                        moment_type=cand.moment_type, title=cand.signals.get("title", ""),
                        language=language, layout=choose_layout(cfg, facecam), facecam=facecam)
        clip_id = dbmod.insert(conn, "clips", moment_id=cand.db_id, duration=plan.duration, title=plan.title,
                               language=language, status="rendering")
        work_dir = work_root / f"clip_{clip_id:05d}"

        # Hook: 3 grounded options, best one used; all 3 stored for the review screen.
        facts = {"game": profile.get("name", ""), "language": language, "moment_type": cand.moment_type,
                 "facts": cand.signals.get("facts", []), "title": plan.title,
                 "transcript": " ".join(w.text for w in cut["words"])[:1500],
                 "chat_sample": [m.text[:80] for m in chat if cand.peak - 5 <= m.t <= cand.peak + 20][:20]}
        hooks = hook_engine.hooks_for_clip(facts, cand.moment_type, language, provider, cfg, conn, seed=clip_id)
        if hooks:
            best = hooks[0]
            plan.hook_text = best.text
            hook_engine.remember(conn, language, best)
            spoken = voiceover.synthesize(best.voice, language, cfg, work_dir)
            if spoken:
                plan.voice_path, plan.voice_seconds = str(spoken[0]), spoken[1]
            plan.hook_seconds = min(float(cfg.get("hooks.max_seconds", 4.5)),
                                    max(float(cfg.get("hooks.min_seconds", 2.5)), plan.voice_seconds + 0.5))

        # Punch-ins on the loudest moments of the finished cut (always one on the payoff).
        if cfg.get("edit.punch_in.enabled", True):
            envelope = []
            for seg in plan.segments:
                envelope += audio_spike.loudness_series(video, 0.2, seg.start, seg.end)
            plan.punch_times = punch_in.emphasis_times(
                envelope, 0.2, plan.peak_clip_time,
                float(cfg.get("edit.punch_in.min_gap_seconds", 4.0)),
                float(cfg.get("edit.punch_in.prominence", 0.6)))

        out_path = clips_dir / f"clip_{clip_id:05d}.mp4"
        render_clip(plan, out_path, cfg, work_dir)

        # QA gate: the file itself, then the originality checklist.
        technical = check_clip(out_path, cfg, cold_open=plan.cold_open)
        originality = check_originality(plan, cfg, raw_window, had_speech=bool(words))
        qa = {"passed": technical["passed"] and originality["passed"],
              "technical": technical, "originality": originality}
        status = "review" if qa["passed"] else "failed_qa"
        dbmod.update(conn, "clips", clip_id, path=str(out_path), qa=qa, status=status, hook=plan.hook_text,
                     hooks=hook_engine.hooks_as_dicts(hooks),
                     plan={"segments": [asdict(s) for s in plan.segments], "cold_open": plan.cold_open,
                           "layout": plan.layout, "facecam": plan.facecam, "punch_times": plan.punch_times,
                           "voice": plan.voice_path is not None, "hook_seconds": plan.hook_seconds})
        failed = [name for part in (technical, originality) for name, c in part["checks"].items() if not c["ok"]]
        log(f"clip {clip_id}: {plan.duration:.1f}s, virality {cand.virality:.0f}, type {cand.moment_type}, "
            f"layout {plan.layout}, hook \"{plan.hook_text}\", {len(plan.punch_times)} punch-in(s), "
            f"QA {'passed' if qa['passed'] else 'FAILED: ' + ', '.join(failed)} -> {out_path}")
        results.append({"clip_id": clip_id, "path": str(out_path), "duration": plan.duration,
                        "virality": cand.virality, "moment_type": cand.moment_type, "hook": plan.hook_text,
                        "hooks": hook_engine.hooks_as_dicts(hooks), "layout": plan.layout,
                        "punch_times": plan.punch_times, "voice": plan.voice_path is not None,
                        "qa": qa, "status": status, "peak_clip_time": plan.peak_clip_time})
    conn.close()
    return results
