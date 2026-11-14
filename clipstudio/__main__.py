"""Command line entry point.

  python -m clipstudio watch                       live: discovery (needs Twitch keys) + pasted links
  python -m clipstudio watch --url twitch.tv/name  live: start with this stream
  python -m clipstudio add <url>                   queue a link for the running watcher (live or VOD)
  python -m clipstudio vod <url> --start 1:00:00 --end 1:30:00   process a VOD now
  python -m clipstudio offline --video file.mp4 --chat chat.jsonl
"""
from __future__ import annotations

import argparse

from .core import db as dbmod
from .core.config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(prog="clipstudio", description="AI clipping studio")
    parser.add_argument("--config", help="path to a config.yaml (default: the one in the project folder)")
    sub = parser.add_subparsers(dest="command", required=True)

    watch = sub.add_parser("watch", help="watch live streams and clip them")
    watch.add_argument("--url", action="append", default=[], help="stream link to watch (repeatable)")
    watch.add_argument("--language", default="en", choices=["en", "hinglish"], help="account set for --url streams")
    watch.add_argument("--no-discover", action="store_true", help="only watch links you give")

    add = sub.add_parser("add", help="queue a stream or VOD link for the running watcher")
    add.add_argument("url")
    add.add_argument("--language", default="en", choices=["en", "hinglish"])
    add.add_argument("--start", help="VOD only: start at this time (1:02:03)")
    add.add_argument("--end", help="VOD only: stop at this time")

    vod = sub.add_parser("vod", help="make clips from a VOD / past broadcast link now")
    vod.add_argument("url")
    vod.add_argument("--language", default="en", choices=["en", "hinglish"])
    vod.add_argument("--start", help="start at this time (1:02:03)")
    vod.add_argument("--end", help="stop at this time")
    vod.add_argument("--channel", default="", help="streamer handle for the credit (detected if omitted)")

    off = sub.add_parser("offline", help="make clips from a video file on disk")
    off.add_argument("--video", required=True, help="path to the video file")
    off.add_argument("--chat", help="chat log, one JSON object per line: {t, user, text}")
    off.add_argument("--words", help="JSON file of word timings (skips Whisper)")
    off.add_argument("--channel", default="", help="streamer handle, used for the on-screen credit")
    off.add_argument("--platform", default="twitch", help="twitch | kick | youtube | file")
    off.add_argument("--language", default="en", choices=["en", "hinglish"], help="language of hook and voice")

    args = parser.parse_args()
    cfg = load_config(args.config)

    if args.command == "watch":
        from .inputs.urls import parse_url
        from .watch.manager import LiveManager

        manager = LiveManager(cfg, discovery=False if args.no_discover else None)
        for url in args.url:
            parsed = parse_url(url)
            if parsed.kind != "live" or not parsed.channel:
                print(f"not a live stream link (use `add` or `vod` for VODs): {url}")
                continue
            print(manager.add_live(parsed, args.language, "manual"))
        print("watching - press Ctrl+C to stop. Clips land in out/clips/, status in data/health.json")
        manager.run()

    elif args.command == "add":
        from .inputs.urls import parse_url
        from .inputs.vod import parse_clock

        parsed = parse_url(args.url)
        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        dbmod.insert(conn, "inputs", url=parsed.url, platform=parsed.platform, kind=parsed.kind,
                     channel=parsed.channel, language=args.language,
                     start=parse_clock(args.start), end=parse_clock(args.end))
        print(f"queued {parsed.platform} {parsed.kind} link - the running `watch` picks it up within a second")

    elif args.command == "vod":
        from .inputs.urls import parse_url
        from .inputs.vod import parse_clock, process_vod
        from .pipeline import Context

        ctx = Context.create(cfg)
        clips = process_vod(ctx, parse_url(args.url), args.language, parse_clock(args.start),
                            parse_clock(args.end), channel=args.channel)
        print(f"done: {len(clips)} clip(s) ready for review")

    elif args.command == "offline":
        from .pipeline import process_video

        clips = process_video(args.video, cfg, chat_log=args.chat, words_file=args.words,
                              channel=args.channel, platform=args.platform, language=args.language)
        print(f"done: {len(clips)} clip(s) ready for review")


if __name__ == "__main__":
    main()
