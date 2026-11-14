"""Renders a ClipPlan into the final 9:16 mp4 with one ffmpeg command.

The command is built as a "filter graph", in this order:
  1. cut each kept segment out of the source and join them (the story cut)
  2. reframe to 1080x1920 (layout)
  3. punch-ins (zoom pushes) on the reframed picture
  4. overlays that must NOT zoom: captions, hook box, streamer credit
  5. audio: duck the stream under the voiceover, mix, normalise loudness
"""
from __future__ import annotations

from pathlib import Path

from ..core import ffmpeg
from ..core.config import Config
from ..core.models import ClipPlan, Segment
from . import captions, hook_overlay, punch_in
from .layout import FACECAM_PANEL_HEIGHT, layout_filter


def render_clip(plan: ClipPlan, out_path: Path, cfg: Config, work_dir: Path) -> Path:
    width = int(cfg.get("edit.width", 1080))
    height = int(cfg.get("edit.height", 1920))
    fps = int(cfg.get("edit.fps", 30))
    safe = cfg.get("edit.safe_zone", {"top": 220, "bottom": 420, "left": 60, "right": 160})
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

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
        graph.append(f"[as{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
    graph.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vcat][acat]")

    # ---- 2. layout ----------------------------------------------------------
    graph.append(layout_filter(plan.layout, width, height, plan.facecam))
    graph.append(f"[base]fps={fps}[framed]")
    last = "framed"

    # ---- 3. punch-ins -------------------------------------------------------
    if plan.punch_times and cfg.get("edit.punch_in.enabled", True):
        cmd_file = punch_in.write_sendcmd(plan.punch_times, plan.duration, fps, width, height,
                                          float(cfg.get("edit.punch_in.max_zoom", 1.12)),
                                          work_dir / "punch.cmd")
        if cmd_file is not None:
            graph.append(f"[{last}]sendcmd=f='{cmd_file}',crop@punch=w={width}:h={height}:x=0:y=0,"
                         f"scale={width}:{height}[punched]")
            last = "punched"

    # ---- 4. overlays --------------------------------------------------------
    # Captions: a slideshow of transparent strips at a fixed height.
    track = captions.build_caption_track(plan.words, plan.duration, cfg, work_dir)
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
        graph.append(f"[{last}][{next_input}:v]overlay={x}:{y}:enable='between(t,0,{plan.hook_seconds:.2f})'[hooked]")
        last, next_input = "hooked", next_input + 1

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

    # ---- 5. audio -----------------------------------------------------------
    audio = "acat"
    if plan.voice_path:
        start = float(cfg.get("voice.start_seconds", 0.15))
        duck_end = start + plan.voice_seconds + 0.2
        inputs += ["-i", str(plan.voice_path)]
        # Stream audio drops under the voice, then comes back.
        graph.append(f"[acat]volume=volume={cfg.get('voice.duck_volume', 0.25)}:"
                     f"enable='between(t,{start:.2f},{duck_end:.2f})'[ducked]")
        graph.append(f"[{next_input}:a]aresample=48000,adelay={int(start * 1000)}:all=1,"
                     f"volume={cfg.get('voice.gain', 1.5)}[voice]")
        graph.append("[ducked][voice]amix=inputs=2:duration=first:normalize=0[mixed]")
        audio, next_input = "mixed", next_input + 1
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
