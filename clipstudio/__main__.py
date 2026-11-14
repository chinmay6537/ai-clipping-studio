"""Command line entry point.

Examples:
  python -m clipstudio offline --video my_vod.mp4 --chat chat.jsonl --channel somestreamer
  python -m clipstudio offline --video my_vod.mp4            (audio spikes only, local Whisper)
"""
from __future__ import annotations

import argparse

from .core.config import load_config
from .pipeline import process_video


def main() -> None:
    parser = argparse.ArgumentParser(prog="clipstudio", description="AI clipping studio")
    sub = parser.add_subparsers(dest="command", required=True)

    off = sub.add_parser("offline", help="make clips from a video file on disk")
    off.add_argument("--video", required=True, help="path to the video file")
    off.add_argument("--chat", help="chat log, one JSON object per line: {t, user, text}")
    off.add_argument("--words", help="JSON file of word timings (skips Whisper)")
    off.add_argument("--channel", default="", help="streamer handle, used for the on-screen credit")
    off.add_argument("--platform", default="twitch", help="twitch | kick | youtube | file")
    off.add_argument("--language", default="en", choices=["en", "hinglish"], help="language of hook and voice")
    off.add_argument("--config", help="path to a config.yaml (default: the one in the project folder)")

    args = parser.parse_args()
    if args.command == "offline":
        cfg = load_config(args.config)
        clips = process_video(args.video, cfg, chat_log=args.chat, words_file=args.words,
                              channel=args.channel, platform=args.platform, language=args.language)
        print(f"done: {len(clips)} clip(s) ready for review")


if __name__ == "__main__":
    main()
