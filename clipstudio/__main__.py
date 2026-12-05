"""Command line entry point.

  python -m clipstudio run                         watcher + review dashboard (normal use)
  python -m clipstudio dashboard                   review dashboard only
  python -m clipstudio watch                       live: discovery (needs Twitch keys) + pasted links
  python -m clipstudio watch --url twitch.tv/name  live: start with this stream
  python -m clipstudio add <url>                   queue a link for the running watcher (live or VOD)
  python -m clipstudio vod <url> --start 1:00:00 --end 1:30:00   process a VOD now
  python -m clipstudio doctor                      check keys, tools and settings before going live
  python -m clipstudio cleanup --dry-run           list old video files that would be deleted
  python -m clipstudio offline --video file.mp4 --chat chat.jsonl
"""
from __future__ import annotations

import argparse

from .core import db as dbmod
from .core.config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(prog="clipstudio", description="AI clipping studio")
    parser.add_argument("--config", help="path to a config.yaml (default: the one in the project folder)")
    parser.add_argument("--profile", help="game profile from profiles/ (e.g. gta6, gta5, valorant)")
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

    dash = sub.add_parser("dashboard", help="open the review dashboard (laptop + phone on the same Wi-Fi)")
    dash.add_argument("--host", help="0.0.0.0 = reachable from your phone; 127.0.0.1 = this computer only")
    dash.add_argument("--port", type=int)

    run = sub.add_parser("run", help="watcher + dashboard together (the normal way to use the studio)")
    run.add_argument("--url", action="append", default=[], help="stream link to watch (repeatable)")
    run.add_argument("--language", default="en", choices=["en", "hinglish"])
    run.add_argument("--no-discover", action="store_true")
    run.add_argument("--port", type=int)

    sub.add_parser("telegram", help="run only the Telegram bot (needs TELEGRAM_BOT_TOKEN)")

    yt = sub.add_parser("youtube-login", help="connect a YouTube channel for automatic uploads (opens a browser)")
    yt.add_argument("--language", required=True, choices=["en", "hinglish"], help="which account set this channel is")

    tt = sub.add_parser("tiktok-login", help="connect a TikTok account for the drafts route")
    tt.add_argument("--language", required=True, choices=["en", "hinglish"])

    sub.add_parser("publish", help="upload due automatic posts once (normally the watcher does this every minute)")

    doc = sub.add_parser("doctor", help="check keys, tools and settings before going live")
    doc.add_argument("--offline", action="store_true", help="skip the checks that need the internet")

    learn = sub.add_parser("learn", help="show what works and suggest setting changes from your results")
    learn.add_argument("--apply", action="store_true", help="save the suggested changes to data/learned.yaml")

    clean = sub.add_parser("cleanup", help="delete old video files the studio no longer needs")
    clean.add_argument("--dry-run", action="store_true", help="only list what would be deleted")

    off = sub.add_parser("offline", help="make clips from a video file on disk")
    off.add_argument("--video", required=True, help="path to the video file")
    off.add_argument("--chat", help="chat log, one JSON object per line: {t, user, text}")
    off.add_argument("--words", help="JSON file of word timings (skips Whisper)")
    off.add_argument("--channel", default="", help="streamer handle, used for the on-screen credit")
    off.add_argument("--platform", default="twitch", help="twitch | kick | youtube | file")
    off.add_argument("--language", default="en", choices=["en", "hinglish"], help="language of hook and voice")

    args = parser.parse_args()
    cfg = load_config(args.config, overrides={"profile": args.profile} if args.profile else None)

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

    elif args.command == "dashboard":
        from .dashboard.app import serve

        serve(cfg, args.host, args.port)

    elif args.command == "run":
        import threading

        from .dashboard.app import serve
        from .inputs.urls import parse_url
        from .watch.manager import LiveManager

        manager = LiveManager(cfg, discovery=False if args.no_discover else None)
        for url in args.url:
            parsed = parse_url(url)
            if parsed.kind == "live" and parsed.channel:
                print(manager.add_live(parsed, args.language, "manual"))
            else:
                print(f"not a live stream link (add VODs from the dashboard): {url}")
        threading.Thread(target=manager.run, daemon=True, name="watcher").start()
        from .notify.telegram import start_bot
        bot = start_bot(cfg)
        if bot:
            print("Telegram bot running")
        try:
            serve(cfg, None, args.port)            # blocks until Ctrl+C
        finally:
            manager.shutdown()
            if bot:
                bot.stop()

    elif args.command == "telegram":
        import os

        from .notify.telegram import TelegramAPI, TelegramBot

        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env first (create a bot with @BotFather).")
        print("Telegram bot running - press Ctrl+C to stop")
        try:
            TelegramBot(cfg, TelegramAPI(token)).run()
        except KeyboardInterrupt:
            pass

    elif args.command == "youtube-login":
        from .publish.youtube import login

        print(f"saved: {login(cfg, args.language)}")

    elif args.command == "tiktok-login":
        from .publish.tiktok import login

        print(f"saved: {login(cfg, args.language)}")

    elif args.command == "publish":
        from .publish import instagram, tiktok, youtube

        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        if not any(m.enabled(cfg) for m in (youtube, tiktok, instagram)):
            print("every platform is in 'export' mode - nothing uploads automatically (post from the Post queue)")
        if youtube.enabled(cfg):
            print(f"YouTube: uploaded {youtube.publish_pending(cfg, conn)} post(s)")
        if tiktok.enabled(cfg):
            print(f"TikTok: sent {tiktok.deliver_due(cfg, conn)} clip(s) to drafts")
        if instagram.enabled(cfg):
            print(f"Instagram: published {instagram.publish_due(cfg, conn)} Reel(s)")

    elif args.command == "doctor":
        from .doctor import print_report, run_checks

        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        raise SystemExit(print_report(run_checks(cfg, conn, network=not args.offline)))

    elif args.command == "learn":
        from .analytics.learn import apply, suggest
        from .analytics.report import build_report

        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        from .publish.youtube import token_path
        if any(token_path(cfg, lang).exists() for lang in ("en", "hinglish")):
            from .analytics.youtube_stats import update_youtube_stats
            print(f"refreshed YouTube stats for {update_youtube_stats(cfg, conn)} post(s)")
        report = build_report(conn, int(cfg.get("learning.days", 30)))
        print(f"{report['posts']} posts ({report['posts_with_stats']} with stats), {report['total_views']} views, "
              f"retention {report['avg_retention']}, earnings ${report['total_earnings']}, "
              f"approval {report['approval']['approval_rate']}%")
        for dim in ("archetype", "moment_type", "length", "streamer"):
            for g in report["by"][dim][:3]:
                print(f"  {dim:12} {g['key']:24} posts {g['posts']:3}  retention {g['retention']}  views {g['avg_views']}")
        suggestions = suggest(cfg, conn)
        for s in suggestions:
            print(("CHANGE " if s["key"] else "ADVICE ") + s["reason"])
        if args.apply and any(s["key"] for s in suggestions):
            print(f"saved to {apply(cfg, [s for s in suggestions if s['key']])} - used from the next start")
        elif not suggestions:
            print("not enough results yet - enter stats in the dashboard's Insights tab")

    elif args.command == "cleanup":
        from .maintenance import cleanup, disk_free_gb

        conn = dbmod.connect(cfg.path("paths.database", "data/studio.db"))
        report = cleanup(cfg, conn, dry_run=args.dry_run)
        for item in report["items"]:
            print(("would delete " if args.dry_run else "deleted ") + item)
        verb = "would free" if args.dry_run else "freed"
        print(f"{verb} {report['freed_mb']} MB ({report['files']} files, {report['folders']} folders); "
              f"{disk_free_gb(cfg)} GB free")

    elif args.command == "offline":
        from .pipeline import process_video

        clips = process_video(args.video, cfg, chat_log=args.chat, words_file=args.words,
                              channel=args.channel, platform=args.platform, language=args.language)
        print(f"done: {len(clips)} clip(s) ready for review")


if __name__ == "__main__":
    main()
