"""The shared pipeline stages.

    detect -> AI select -> story cut -> hook + voice -> render -> QA -> review queue

`process_video` runs everything on one file on disk. Live streams and VODs
detect candidates their own way (rolling buffers, audio-first downloads) and
then hand them to the same `clip_candidates`, so every source gets exactly
the same selection, editing and QA.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .core import db as dbmod
from .core import ffmpeg
from .core.config import Config, load_profile
from .core.hinglish import prepare_caption_words
from .core.llm import make_provider
from .core.models import Candidate, ChatMessage, ClipPlan, Word
from .core.transcribe import make_transcriber
from .detect import audio_spike, chat_spike, scorer, select
from .edit import meme, punch_in, voiceover
from .edit.layout import choose_layout, facecam_for_channel
from .edit.style import style_overrides
from .edit.tracking import clip_focus_path
from .edit.render import render_clip
from .campaigns import briefs
from .hooks import engine as hook_engine
from .qa.critic import critic_gate
from .qa.originality import check_originality
from .qa.technical import check_clip
from .story.cut import build_cut
from .writer.metadata import write_metadata


@dataclass
class Context:
    """Everything the stages need, bundled so it can be passed around.
    One Context per thread (SQLite connections must not be shared)."""
    cfg: Config
    conn: object
    provider: object
    transcriber: object
    profile: dict
    log: object = print

    @classmethod
    def create(cls, cfg: Config, words_file: str | Path | None = None, log=print) -> "Context":
        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        return cls(cfg, conn, make_provider(cfg, conn), make_transcriber(cfg, words_file), load_profile(cfg), log)


@dataclass
class Source:
    """Who the footage belongs to (for the credit, facecam memory and the DB)."""
    stream_id: int
    channel: str = ""
    platform: str = "file"
    language: str = "en"
    profile: dict | None = None        # the stream's game profile (None = the default one)

    @property
    def credit(self) -> str:
        prefix = {"twitch": "twitch.tv/", "kick": "kick.com/", "youtube": "youtube.com/@"}.get(self.platform, "")
        return f"{prefix}{self.channel}" if self.channel else ""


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


def signal_series(cfg: Config, profile: dict, chat: list[ChatMessage], loudness_db: list[float],
                  duration: float, clip_heat: list[float] | None = None):
    """Chat + audio (+ viewer clips) -> per-bucket scores. Shared by files, VODs and live."""
    bucket = float(cfg.get("detect.bucket_seconds", 5))
    baseline = int(float(cfg.get("detect.baseline_seconds", 120)) // bucket)
    min_buckets = int(cfg.get("detect.min_baseline_buckets", 4))
    moods, clip_calls = chat_spike.build_matchers(profile)
    buckets = chat_spike.bucket_chat(chat, bucket, duration, moods, clip_calls)
    chat_z = chat_spike.chat_scores(buckets, baseline, min_buckets,
                                    float(cfg.get("detect.chat.min_std", 1.0)),
                                    float(cfg.get("detect.chat.hype_bonus", 0.5)),
                                    float(cfg.get("detect.chat.clip_call_bonus", 1.5)))
    audio_z = audio_spike.audio_scores(loudness_db, baseline, min_buckets,
                                       float(cfg.get("detect.audio.min_std_db", 2.0)))
    scores = scorer.combine(chat_z, audio_z, clip_heat, cfg)
    return scores, chat_z, audio_z, buckets


def store_candidates(ctx: Context, src: Source, candidates: list[Candidate]) -> None:
    for cand in candidates:
        cand.db_id = dbmod.insert(ctx.conn, "moments", stream_id=src.stream_id, start=cand.start, end=cand.end,
                                  peak=cand.peak, score=cand.score, signals=cand.signals)


def transcribe_candidate(ctx: Context, cand: Candidate, default_video: str) -> list[Word]:
    """Words for a candidate (a little before and after it), in stream time."""
    video = cand.video or default_video
    length = ffmpeg.probe(video)["duration"]
    local_start = max(0.0, cand.start - 5 - cand.offset)
    local_end = min(length, cand.end + 2 - cand.offset)
    raw = ctx.transcriber.transcribe(video, local_start, local_end)
    if cand.offset:
        raw = [Word(w.start + cand.offset, w.end + cand.offset, w.text) for w in raw]
    # Drop Whisper hallucinations; Hindi in Devanagari -> Roman Hinglish (unless configured otherwise).
    return prepare_caption_words(raw, ctx.cfg, ctx.provider, ctx.log)


def clip_candidates(ctx: Context, src: Source, candidates: list[Candidate], chat: list[ChatMessage],
                    default_video: str = "", fetch_video=None, words_cache: list[Word] | None = None,
                    max_clips: int | None = None, progress=None) -> list[dict]:
    """AI selection + editing + QA for candidates that are already in the DB.
    Returns one dict per finished clip.

    fetch_video: optional callable(candidate) used for VODs - the cheap pass
    runs on audio only, and real footage is downloaded just for the shortlist."""
    cfg, conn, provider = ctx.cfg, ctx.conn, ctx.provider
    if not candidates:
        return []

    report = progress or (lambda *a: None)
    # Words per candidate: from the full transcript when there is one, otherwise
    # transcribe only the candidate windows (keeps cost near zero).
    if words_cache is not None:
        words_for = {i: [w for w in words_cache if w.end > c.start - 5 and w.start < c.end + 2]
                     for i, c in enumerate(candidates)}
    else:
        words_for = {i: transcribe_candidate(ctx, c, default_video) for i, c in enumerate(candidates)}

    # Two-pass AI selection. Candidates found from the transcript arrive already scored.
    profile = src.profile or ctx.profile
    unscored = [c for c in candidates if c.cheap_score is None]
    if unscored:
        select.cheap_pass(unscored, {i: words_for[candidates.index(c)] for i, c in enumerate(unscored)}, chat,
                          provider, cfg, profile)
    size = int(max_clips or cfg.get("detect.shortlist_size", 3))
    min_score = float(cfg.get("detect.min_cheap_score", 45))
    shortlist = sorted((c for c in candidates if (c.cheap_score or 0) >= min_score),
                       key=lambda c: c.cheap_score, reverse=True)[:size]
    if fetch_video is not None:
        fetched = []
        for cand in shortlist:
            try:
                fetch_video(cand)
                fetched.append(cand)
            except Exception as e:                    # download failed: skip this moment, keep the rest
                cand.why = f"footage download failed: {e}"
                ctx.log(f"moment {cand.db_id}: {cand.why}")
        shortlist = fetched
    indexes = {id(c): i for i, c in enumerate(candidates)}
    kept = select.strong_pass(shortlist, indexes, words_for, chat, default_video, provider, cfg, profile)
    for cand in candidates:
        status = "kept" if cand in kept else "shortlisted" if cand in shortlist else "rejected"
        dbmod.update(conn, "moments", cand.db_id, cheap_score=cand.cheap_score, virality=cand.virality,
                     moment_type=cand.moment_type, why=cand.why, status=status)
    ctx.log(f"select: {len(candidates)} candidate(s), {len(shortlist)} shortlisted, {len(kept)} kept "
            f"(AI provider: {provider.name})")

    results = []
    for n, cand in enumerate(kept):
        report("editing", 60 + int(35 * n / max(len(kept), 1)), f"editing clip {n + 1} of {len(kept)}")
        try:
            result = make_clip(ctx, src, cand, words_for[indexes[id(cand)]], chat, default_video)
            if result is not None:
                results.append(result)
        except ffmpeg.FFmpegError as e:
            ctx.log(f"render failed for moment {cand.db_id}: {e}")
    return results


def plan_punches(cfg: Config, plan: ClipPlan) -> list[float]:
    """Punch-ins on the loudest moments of the finished cut (always one on the payoff)."""
    if not cfg.get("edit.punch_in.enabled", True):
        return []
    envelope = []
    for seg in plan.segments:
        a, b = max(0.0, seg.start - plan.source_offset), seg.end - plan.source_offset
        if b - a > 0.05:
            envelope += audio_spike.loudness_series(plan.source, 0.2, a, b)
    return punch_in.emphasis_times(envelope, 0.2, plan.peak_clip_time,
                                   float(cfg.get("edit.punch_in.min_gap_seconds", 4.0)),
                                   float(cfg.get("edit.punch_in.prominence", 0.6)))


def plan_to_json(plan: ClipPlan, **extra) -> dict:
    """Everything needed to re-render the clip later (quick fixes in the dashboard)."""
    return dict(asdict(plan), **extra)


def run_qa(cfg: Config, plan: ClipPlan, out_path: Path, raw_window: tuple[float, float], had_speech: bool,
           campaign=None) -> dict:
    """The QA gate: the file itself, the originality checklist, and the campaign's length rules."""
    technical = check_clip(out_path, cfg, cold_open=plan.cold_open)
    originality = check_originality(plan, cfg, raw_window, had_speech=had_speech)
    campaign_problems = briefs.problems(campaign, plan.duration - (float(cfg.get("story.cold_open_seconds", 1.0))
                                                                   if plan.cold_open else 0.0), [], {})
    return {"passed": technical["passed"] and originality["passed"] and not campaign_problems,
            "technical": technical, "originality": originality, "campaign": campaign_problems}


def failed_checks(qa: dict) -> list[str]:
    names = [name for part in ("technical", "originality") for name, c in qa[part]["checks"].items() if not c["ok"]]
    return names + qa.get("campaign", [])


def make_clip(ctx: Context, src: Source, cand: Candidate, words: list[Word], chat: list[ChatMessage],
              default_video: str) -> dict:
    """Story cut -> hook -> voice -> edit plan -> render -> QA for one moment."""
    conn, provider = ctx.conn, ctx.provider
    profile = src.profile or ctx.profile
    video = cand.video or default_video
    clips_dir = ctx.cfg.path("paths.clips", "out/clips")
    work_root = ctx.cfg.path("paths.work", "data/work")

    # A streamer who asked not to be clipped is skipped, even mid-stream.
    if src.channel and src.channel.lower() in {c.lower() for c in ctx.cfg.get("watch.blocklist", []) or []}:
        ctx.log(f"skipped moment from {src.channel}: on the blocklist")
        return None

    # A campaign streamer's clip follows that campaign's brief (length rules win).
    campaign = briefs.find_for(conn, src.channel, src.language)
    cfg = ctx.cfg.with_overrides(briefs.length_overrides(campaign))

    raw_window = (cand.start, cand.end)
    cut = build_cut(cand.start, cand.end, cand.peak, words, cfg)
    facecam = facecam_for_channel(conn, src.channel, video, cand.peak - cand.offset, provider, cfg)
    plan = ClipPlan(source=video, source_offset=cand.offset, segments=cut["segments"], words=cut["words"],
                    peak_clip_time=cut["peak_clip_time"], cold_open=cut["cold_open"], credit=src.credit,
                    moment_type=cand.moment_type, title=cand.signals.get("title", ""),
                    language=src.language, layout=choose_layout(cfg, facecam), facecam=facecam)
    clip_id = dbmod.insert(conn, "clips", moment_id=cand.db_id, duration=plan.duration, title=plan.title,
                           language=src.language, status="rendering", campaign_id=campaign.id if campaign else None)
    work_dir = work_root / f"clip_{clip_id:05d}"
    cfg = cfg.with_overrides(style_overrides(cfg, src.language, clip_id))   # this account set's look

    # Hook: 3 grounded options, best one used; all 3 stored for the review screen.
    facts = {"game": profile.get("name", ""), "language": src.language, "moment_type": cand.moment_type,
             "facts": cand.signals.get("facts", []), "title": plan.title,
             "transcript": " ".join(w.text for w in cut["words"])[:1500],
             "chat_sample": [m.text[:80] for m in chat if cand.peak - 5 <= m.t <= cand.peak + 20][:20]}
    hooks = hook_engine.hooks_for_clip(facts, cand.moment_type, src.language, provider, cfg, conn, seed=clip_id,
                                       profile=profile)
    if hooks:
        best = hooks[0]
        plan.hook_text = best.text
        hook_engine.remember(conn, src.language, best, clip_id)
        spoken = voiceover.synthesize(best.voice, src.language, cfg, work_dir)
        if spoken:
            plan.voice_path, plan.voice_seconds = str(spoken[0]), spoken[1]
        plan.hook_seconds = min(float(cfg.get("hooks.max_seconds", 4.5)),
                                max(float(cfg.get("hooks.min_seconds", 2.5)), plan.voice_seconds + 0.5))
    metadata = write_metadata(facts, plan.hook_text, src.language, profile, provider, cfg)

    plan.punch_times = plan_punches(cfg, plan)
    meme.plan_memes(cfg, plan, seed=clip_id, profile=profile)
    if plan.layout == "focus":
        plan.focus_path = clip_focus_path(plan, video)        # the crop follows the action
    out_path = clips_dir / f"clip_{clip_id:05d}.mp4"
    render_clip(plan, out_path, cfg, work_dir)
    qa = run_qa(cfg, plan, out_path, raw_window, bool(words), campaign)
    status = "review" if qa["passed"] else "failed_qa"
    dbmod.update(conn, "clips", clip_id, path=str(out_path), qa=qa, status=status, hook=plan.hook_text,
                 hooks=hook_engine.hooks_as_dicts(hooks), metadata=metadata, duration=plan.duration,
                 plan=plan_to_json(plan, peak_source=cand.peak, raw_window=list(raw_window),
                                   source_words=[asdict(w) for w in words], hook_index=0))
    if status == "review":
        status = critic_gate(ctx, clip_id)            # AI critic: score, one re-edit, or drop / block
        row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        plan.hook_text, out_path = row["hook"] or plan.hook_text, Path(row["path"])
    failed = failed_checks(qa)
    ctx.log(f"clip {clip_id}: {plan.duration:.1f}s, virality {cand.virality:.0f}, type {cand.moment_type}, "
            f"layout {plan.layout}, hook \"{plan.hook_text}\", {len(plan.punch_times)} punch-in(s)"
            f"{', campaign ' + campaign.name if campaign else ''}, "
            f"QA {'passed' if qa['passed'] else 'FAILED: ' + ', '.join(failed)} -> {out_path}")
    return {"clip_id": clip_id, "path": str(out_path), "duration": plan.duration,
            "virality": cand.virality, "moment_type": cand.moment_type, "hook": plan.hook_text,
            "hooks": hook_engine.hooks_as_dicts(hooks), "layout": plan.layout, "metadata": metadata,
            "punch_times": plan.punch_times, "voice": plan.voice_path is not None,
            "qa": qa, "status": status, "peak_clip_time": plan.peak_clip_time,
            "campaign": campaign.name if campaign else None}


def full_transcript(ctx: Context, video: str, duration: float, offset: float = 0.0, progress=None) -> list[Word]:
    """Transcribes the whole file in 10-minute pieces (progress-friendly), in video time."""
    report = progress or (lambda *a: None)
    words: list[Word] = []
    step = 600.0
    t = 0.0
    while t < duration:
        report("transcribing", 10 + int(30 * t / max(duration, 1)), f"transcribing {t / 60:.0f}-{min(duration, t + step) / 60:.0f} min")
        words += [Word(w.start + offset, w.end + offset, w.text)
                  for w in ctx.transcriber.transcribe(video, t, min(duration, t + step))]
        t += step
    return prepare_caption_words(words, ctx.cfg, ctx.provider, ctx.log)


def find_all_candidates(ctx: Context, video: str, duration: float, chat: list[ChatMessage], finder: str,
                        max_clips: int, profile: dict, offset: float = 0.0, heat=None, progress=None):
    """Spike candidates (chat / audio / viewer clips) and/or transcript candidates.
    finder: spikes | transcript | auto (both). Returns (candidates, words or None)."""
    from .detect import transcript_moments

    cfg = ctx.cfg
    report = progress or (lambda *a: None)
    bucket = float(cfg.get("detect.bucket_seconds", 5))
    candidates: list[Candidate] = []
    if finder in ("spikes", "auto"):
        report("finding", 5, "measuring chat and audio spikes")
        scores, chat_z, audio_z, buckets = signal_series(cfg, profile, chat, audio_spike.loudness_series(video, bucket),
                                                         duration, heat)
        candidates = scorer.find_candidates(scores, chat_z, audio_z, buckets, duration, cfg)
        for c in candidates:
            c.start, c.end, c.peak = c.start + offset, c.end + offset, c.peak + offset
            c.signals["bucket_t"] += offset
    words = None
    if finder in ("transcript", "auto"):
        words = full_transcript(ctx, video, duration, offset, progress)
        report("finding", 45, "picking the best moments from what is said")
        per_second = audio_spike.loudness_series(video, 1.0)
        found = transcript_moments.find_moments(
            [Word(w.start - offset, w.end - offset, w.text) for w in words], per_second, ctx.provider, cfg,
            max_clips, profile.get("name", ""))
        for c in found:
            c.start, c.end, c.peak = c.start + offset, c.end + offset, c.peak + offset
        candidates = transcript_moments.merge(candidates, found)
    return candidates, words


def process_video(video: str | Path, cfg: Config, chat_log: str | Path | None = None,
                  words_file: str | Path | None = None, channel: str = "", platform: str = "file",
                  language: str = "en", log=print, finder: str | None = None, max_clips: int | None = None,
                  progress=None) -> list[dict]:
    """Runs the whole pipeline on one video file (an upload, a download, a recording).

    finder: "spikes" (chat/audio, best for gameplay), "transcript" (what is said,
    best for podcasts and talking videos) or "auto" (both). Default: vod.moment_finder."""
    video = str(video)
    ctx = Context.create(cfg, words_file, log)
    report = progress or (lambda *a: None)
    try:
        duration = ffmpeg.probe(video)["duration"]
        src = Source(dbmod.insert(ctx.conn, "streams", platform=platform, channel=channel or Path(video).stem,
                                  url=video), channel, platform, language)
        chat = load_chat_log(chat_log)
        finder = finder or cfg.get("vod.moment_finder", "auto")
        max_clips = int(max_clips or cfg.get("detect.shortlist_size", 3))
        candidates, words = find_all_candidates(ctx, video, duration, chat, finder, max_clips, ctx.profile,
                                                progress=progress)
        log(f"detect: {len(candidates)} candidate window(s) in {duration:.0f}s of video")
        store_candidates(ctx, src, candidates)
        report("selecting", 55, f"choosing from {len(candidates)} candidate moments")
        return clip_candidates(ctx, src, candidates, chat, default_video=video, words_cache=words,
                               max_clips=max_clips, progress=progress)
    finally:
        ctx.conn.close()
