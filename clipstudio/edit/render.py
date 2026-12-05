"""Renders a ClipPlan into the final 9:16 mp4 with one ffmpeg command.

The command is built as a "filter graph", in this order:
  1. cut each kept segment out of the source and join them (the story cut)
  2. speed ramp into the payoff, then the freeze frame on it (meme edits), if planned
  3. reframe to 1080x1920 (layout)
  4. punch-ins and shake on the reframed picture
  5. overlays that must NOT zoom: captions, hook box, emoji pop, streamer credit
  6. audio: duck the stream under the voiceover, add sound effects, normalise loudness

Times in the plan are in the clip's timeline BEFORE the freeze; everything
after the freeze point is shifted by the freeze length here (meme.to_final_time).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from ..core import ffmpeg
from ..core.config import Config
from ..core.models import ClipPlan, Segment, Word
from . import captions, hook_overlay, meme, punch_in, sfx
from .layout import FACECAM_PANEL_HEIGHT, layout_filter

AUDIO_FORMAT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"


def emoji_images(name: str, size: int, cfg: Config, work_dir: Path) -> tuple[Path, Path] | None:
    """The emoji at 70% and 100% size: showing the small one for a few frames
    first makes it "pop" in."""
    src = cfg.root / "assets" / "emoji" / f"{name}.png"
    if not src.exists():
        return None
    out = []
    for scale, tag in ((0.7, "small"), (1.0, "full")):
        path = work_dir / f"emoji_{name}_{tag}.png"
        px = int(size * scale) // 2 * 2
        Image.open(src).convert("RGBA").resize((px, px), Image.LANCZOS).save(path)
        out.append(path)
    return out[0], out[1]


def focus_settings(plan: ClipPlan, cfg: Config, work_dir: Path, final) -> dict:
    """Crop size and the moving crop position for the "focus" layout."""
    info = ffmpeg.probe(str(plan.source))
    src_w, src_h = info["width"], info["height"]
    crop_w = min(src_w, int(src_h * float(cfg.get("edit.focus_aspect", 0.8))) // 2 * 2)

    def x_for(centre: float) -> int:
        return int(min(max(centre * src_w - crop_w / 2, 0), src_w - crop_w)) // 2 * 2

    path = plan.focus_path or []
    x0 = x_for(path[0][1]) if path else (src_w - crop_w) // 2
    lines, last = [], x0
    for t, centre in path:
        x = x_for(centre)
        if abs(x - last) >= 2:
            lines.append(f"{final(t):.3f} crop@focus x {x};")
            last = x
    cmd = None
    if lines:
        cmd = work_dir / "focus.cmd"
        cmd.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"crop_w": crop_w, "x0": x0, "cmd": cmd}


def render_clip(plan: ClipPlan, out_path: Path, cfg: Config, work_dir: Path) -> Path:
    width = int(cfg.get("edit.width", 1080))
    height = int(cfg.get("edit.height", 1920))
    fps = int(cfg.get("edit.fps", 30))
    safe = cfg.get("edit.safe_zone", {"top": 220, "bottom": 420, "left": 60, "right": 160})
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final = lambda t: meme.to_final_time(t, plan)           # noqa: E731  (clip time -> rendered time)

    # Segments are in stream time; the source file starts at plan.source_offset.
    # (Clamped at 0: a cut can never reach before the start of a window file.)
    segments = [Segment(max(0.0, s.start - plan.source_offset), s.end - plan.source_offset)
                for s in plan.segments if s.end - plan.source_offset > 0.05]

    # Read only the part of the source we need (fast seek), then cut inside it.
    win_start = min(s.start for s in segments)
    win_end = max(s.end for s in segments)
    inputs = ["-ss", f"{win_start:.3f}", "-t", f"{win_end - win_start + 0.5:.3f}", "-i", str(plan.source)]
    next_input = 1

    # ---- 1. story cut -------------------------------------------------------
    n = len(segments)
    graph = [f"[0:v]split={n}" + "".join(f"[vs{i}]" for i in range(n)),
             f"[0:a]asplit={n}" + "".join(f"[as{i}]" for i in range(n))]
    for i, seg in enumerate(segments):
        a, b = seg.start - win_start, seg.end - win_start
        graph.append(f"[vs{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        graph.append(f"[as{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,{AUDIO_FORMAT}[a{i}]")
    graph.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vcat][acat]")
    video, audio = "vcat", "acat"

    # ---- 2a. speed ramp into the payoff -------------------------------------------
    if plan.ramp_start is not None and plan.ramp_end is not None and plan.ramp_speed > 1:
        a, b, sp = plan.ramp_start, plan.ramp_end, plan.ramp_speed
        graph += [
            f"[{video}]split=3[ra][rb][rc]",
            f"[ra]trim=end={a:.3f},setpts=PTS-STARTPTS[r1]",
            f"[rb]trim=start={a:.3f}:end={b:.3f},setpts=(PTS-STARTPTS)/{sp:.3f}[r2]",
            f"[rc]trim=start={b:.3f},setpts=PTS-STARTPTS[r3]",
            "[r1][r2][r3]concat=n=3:v=1:a=0[vramp]",
            f"[{audio}]asplit=3[qa][qb][qc]",
            f"[qa]atrim=end={a:.3f},asetpts=PTS-STARTPTS[q1]",
            f"[qb]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,atempo={sp:.3f}[q2]",   # faster, same pitch
            f"[qc]atrim=start={b:.3f},asetpts=PTS-STARTPTS[q3]",
            "[q1][q2][q3]concat=n=3:v=0:a=1[aramp]",
        ]
        video, audio = "vramp", "aramp"

    # ---- 2b. freeze frame ------------------------------------------------------
    if plan.freeze_at is not None and plan.freeze_seconds > 0:
        t, hold = meme.ramp_time(plan.freeze_at, plan), plan.freeze_seconds
        graph += [
            f"[{video}]split=3[fa][fb][fc]",
            f"[fa]trim=end={t:.3f},setpts=PTS-STARTPTS[f1]",
            # one frame, cloned for `hold` seconds
            f"[fb]trim=start={t:.3f}:duration={1 / fps:.4f},setpts=PTS-STARTPTS,"
            f"tpad=stop_mode=clone:stop_duration={hold:.3f},trim=duration={hold:.3f},setpts=PTS-STARTPTS[f2]",
            f"[fc]trim=start={t:.3f},setpts=PTS-STARTPTS[f3]",
            "[f1][f2][f3]concat=n=3:v=1:a=0[vfrozen]",
            f"[{audio}]asplit=2[za][zb]",
            f"[za]atrim=end={t:.3f},asetpts=PTS-STARTPTS[z1]",
            f"aevalsrc=0|0:s=48000:d={hold:.3f},{AUDIO_FORMAT}[z2]",   # the stream goes silent; the impact SFX fills it
            f"[zb]atrim=start={t:.3f},asetpts=PTS-STARTPTS[z3]",
            "[z1][z2][z3]concat=n=3:v=0:a=1[afrozen]",
        ]
        video, audio = "vfrozen", "afrozen"

    # ---- 3. layout ----------------------------------------------------------
    focus = focus_settings(plan, cfg, work_dir, final) if plan.layout == "focus" else None
    graph.append(layout_filter(plan.layout, width, height, plan.facecam, focus).replace("[vcat]", f"[{video}]", 1))
    graph.append(f"[base]fps={fps}[framed]")
    last = "framed"

    # ---- 4. punch-ins + shake -------------------------------------------------
    punches = [final(t) for t in plan.punch_times] if cfg.get("edit.punch_in.enabled", True) else []
    cmd_file = punch_in.write_sendcmd(punches, plan.duration, fps, width, height,
                                      float(cfg.get("edit.punch_in.max_zoom", 1.12)),
                                      work_dir / "punch.cmd", meme.shake_final_times(plan))
    if cmd_file is not None:
        graph.append(f"[{last}]sendcmd=f='{cmd_file}',crop@punch=w={width}:h={height}:x=0:y=0,"
                     f"scale={width}:{height}[punched]")
        last = "punched"

    # ---- 5. overlays --------------------------------------------------------
    # Captions: a slideshow of transparent strips at a fixed height.
    words = [Word(final(w.start), final(w.end), w.text) for w in plan.words]
    track = captions.build_caption_track(words, plan.duration, cfg, work_dir)
    if track is not None:
        inputs += ["-f", "concat", "-safe", "0", "-i", str(track)]
        strip_y, _ = captions.strip_geometry(cfg)
        graph.append(f"[{last}][{next_input}:v]overlay=0:{strip_y}:eof_action=pass[capped]")
        last, next_input = "capped", next_input + 1

    # Hook: a text box for the first seconds, placed clear of faces and captions.
    if plan.hook_text and plan.hook_seconds > 0:
        hook_png, box_w, box_h = hook_overlay.render_hook(plan.hook_text, cfg, work_dir / "hook.png")
        x, y = hook_overlay.hook_position(plan.layout, box_w, box_h, cfg)
        inputs += ["-i", str(hook_png)]
        graph.append(f"[{last}][{next_input}:v]overlay={x}:{y}:"
                     f"enable='between(t,0,{final(plan.hook_seconds):.2f})'[hooked]")
        last, next_input = "hooked", next_input + 1

    # Emoji pop at the payoff: small for a few frames, then full size.
    if plan.emoji:
        size = int(cfg.get("edit.meme.emoji_size", 250))
        images = emoji_images(plan.emoji["name"], size, cfg, work_dir)
        if images:
            t0 = final(plan.emoji["t"])                 # on the payoff = while the freeze frame holds
            t1, t2 = t0 + 0.1, t0 + float(plan.emoji.get("seconds", 1.3))
            caption_top, _ = captions.strip_geometry(cfg)
            y = caption_top - size - 30
            if plan.emoji.get("side") == "left":
                x_full = safe["left"] + 20
            else:
                x_full = width - safe["right"] - size - 20
            small_px = int(size * 0.7) // 2 * 2
            off = (size - small_px) // 2
            inputs += ["-i", str(images[0]), "-i", str(images[1])]
            graph.append(f"[{last}][{next_input}:v]overlay={x_full + off}:{y + off}:"
                         f"enable='between(t,{t0:.2f},{t1:.2f})'[emo1]")
            graph.append(f"[emo1][{next_input + 1}:v]overlay={x_full}:{y}:enable='between(t,{t1:.2f},{t2:.2f})'[emoji]")
            last, next_input = "emoji", next_input + 2

    # Streamer credit: one still image shown for the whole clip.
    if plan.credit and cfg.get("edit.credit.enabled", True):
        credit_png = captions.render_credit(plan.credit, cfg, work_dir / "credit.png")
        inputs += ["-i", str(credit_png)]
        # With a facecam on top, keep the credit off the streamer's face:
        # tuck it into the bottom-left corner of the facecam panel.
        credit_y = FACECAM_PANEL_HEIGHT - 70 if plan.layout == "facecam_split" else safe["top"]
        graph.append(f"[{last}][{next_input}:v]overlay={safe['left']}:{credit_y}[credited]")
        last, next_input = "credited", next_input + 1

    graph.append(f"[{last}]format=yuv420p[vout]")

    # ---- 6. audio -----------------------------------------------------------
    mix = [audio]
    if plan.voice_path:
        start = float(cfg.get("voice.start_seconds", 0.15))
        duck_end = start + plan.voice_seconds + 0.2
        inputs += ["-i", str(plan.voice_path)]
        # Stream audio drops under the voice, then comes back.
        graph.append(f"[{audio}]volume=volume={cfg.get('voice.duck_volume', 0.25)}:"
                     f"enable='between(t,{start:.2f},{duck_end:.2f})'[ducked]")
        graph.append(f"[{next_input}:a]{AUDIO_FORMAT},adelay={int(start * 1000)}:all=1,"
                     f"volume={cfg.get('voice.gain', 1.5)}[voice]")
        mix, next_input = ["ducked", "voice"], next_input + 1
    for k, effect in enumerate(plan.sfx):
        path = sfx.sfx_path(effect["name"], cfg)
        if path is None:
            continue
        t = final(effect["t"])
        inputs += ["-i", str(path)]
        graph.append(f"[{next_input}:a]{AUDIO_FORMAT},adelay={int(t * 1000)}:all=1,"
                     f"volume={float(effect.get('gain', 0.6)):.2f}[fx{k}]")
        mix.append(f"fx{k}")
        next_input += 1
    if len(mix) > 1:
        graph.append("".join(f"[{m}]" for m in mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0[mixed]")
        audio = "mixed"
    lufs = cfg.get("edit.loudness_lufs", -14)
    graph.append(f"[{audio}]loudnorm=I={lufs}:TP=-1.5:LRA=11,aresample=48000[aout]")

    encoder = ffmpeg.pick_encoder(cfg.get("edit.encoder", "auto"))
    if encoder == "libx264":
        video_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    else:
        video_args = ["-c:v", encoder, "-b:v", str(cfg.get("edit.video_bitrate", "8M"))]

    ffmpeg.run([*inputs, "-filter_complex", ";".join(graph),
                "-map", "[vout]", "-map", "[aout]", *video_args,
                "-c:a", "aac", "-b:a", "160k", "-t", f"{plan.duration:.3f}",
                "-movflags", "+faststart", str(out_path)])
    return out_path
