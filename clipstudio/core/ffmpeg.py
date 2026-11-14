"""Small helpers for running ffmpeg / ffprobe."""
from __future__ import annotations

import json
import platform
import subprocess


class FFmpegError(RuntimeError):
    pass


def run(args: list[str], capture_stdout: bool = False) -> bytes:
    """Runs ffmpeg with the given arguments. Raises FFmpegError with the
    last lines of ffmpeg's own error text if it fails."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
                          stderr=subprocess.PIPE)
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace")[-1500:]
        raise FFmpegError(f"ffmpeg failed:\n{tail}")
    return proc.stdout or b""


def probe(path: str) -> dict:
    """Returns basic facts about a media file: size, fps, duration, audio."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout
    info = json.loads(out)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    fps = 0.0
    if video:
        num, _, den = video.get("avg_frame_rate", "0/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return {
        "width": int(video["width"]) if video else 0,
        "height": int(video["height"]) if video else 0,
        "fps": fps,
        "duration": float(info["format"].get("duration", 0)),
        "has_audio": audio is not None,
        "video_codec": video.get("codec_name") if video else None,
    }


def pick_encoder(setting: str = "auto") -> str:
    """'auto' = Apple hardware encoder on a Mac, libx264 everywhere else."""
    if setting != "auto":
        return setting
    return "h264_videotoolbox" if platform.system() == "Darwin" else "libx264"


def extract_frames(path: str, times: list[float], width: int = 512) -> list[bytes]:
    """Grabs one JPEG frame at each time (seconds). Used to show the AI
    what is actually on screen."""
    frames = []
    for t in times:
        data = run(["-ss", f"{max(t, 0):.3f}", "-i", str(path), "-frames:v", "1",
                    "-vf", f"scale={width}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "-"],
                   capture_stdout=True)
        if data:
            frames.append(data)
    return frames
