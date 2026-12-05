"""Pre-launch setup check:  python -m clipstudio doctor

Checks every piece the studio depends on and says exactly how to fix what
is missing. Run it after filling in .env, and again on the server.
Each check returns ("ok" | "warn" | "fail", what it found, how to fix).
"""
from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path

from .core.config import Config, load_profile

OK, WARN, FAIL = "ok", "warn", "fail"


def _tool_version(cmd: list[str]) -> str | None:
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
        return out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_tools(cfg: Config) -> list[tuple]:
    from .watch.recorder import tool

    out = []
    for name, args in (("ffmpeg", ["-version"]), ("ffprobe", ["-version"]),
                       ("streamlink", ["--version"]), ("yt-dlp", ["--version"])):
        version = _tool_version([tool(name), *args])
        out.append(("tool " + name, OK if version else FAIL, version or "not found",
                    "" if version else (f"brew install {name}" if name.startswith("ff")
                                        else ".venv/bin/pip install -r requirements.txt")))
    return out


def check_anthropic(cfg: Config, client=None) -> list[tuple]:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return [("Claude API key", FAIL, "ANTHROPIC_API_KEY is not set - the studio runs on simple offline rules",
                 "docs/SETUP.md section 2")]
    try:
        import anthropic

        client = client or anthropic.Anthropic()
        out = []
        for setting in ("llm.cheap_model", "llm.strong_model"):
            model = cfg.get(setting)
            client.models.retrieve(model)          # free: checks the key and access to the model
            out.append((f"Claude model {model}", OK, "key works, model available", ""))
        return out
    except Exception as e:                          # bad key, no credit, network...
        return [("Claude API key", FAIL, f"the key did not work: {str(e)[:160]}",
                 "check the key at console.anthropic.com (and that the account has credit)")]


def check_twitch(cfg: Config, profile: dict, helix=None) -> list[tuple]:
    from .core import twitch

    if not twitch.has_credentials():
        return [("Twitch app", WARN, "no TWITCH_CLIENT_ID / SECRET - pasted links work, auto-discovery is off",
                 "docs/SETUP.md section 3")]
    try:
        from .inputs.discovery import discovery_categories

        helix = helix or twitch.Helix()
        languages = cfg.get("watch.languages", ["en"]) or ["en"]
        out = []
        for category in discovery_categories(cfg, profile):
            game_id = None if category == "*" else helix.game_id(category)
            if category != "*" and not game_id:
                out.append(("Twitch app", FAIL, f"keys work, but Twitch has no category '{category}'",
                            "fix watch.categories in config.yaml (or the game profile)"))
                continue
            live = helix.live_streams(game_id, languages, pages=1)
            label = "all categories" if category == "*" else f"'{category}'"
            out.append(("Twitch app", OK if live else WARN, f"keys work; {label}: {len(live)}+ live streams",
                        "" if live else "nobody is live there right now"))
        return out
    except Exception as e:
        return [("Twitch app", FAIL, f"Twitch login failed: {str(e)[:160]}", "re-copy the client id and secret")]


def check_transcription(cfg: Config) -> list[tuple]:
    from .core.transcribe import auto_provider

    choice = cfg.get("transcribe.provider", "auto")
    try:
        choice = auto_provider() if choice == "auto" else choice
    except RuntimeError as e:
        return [("speech-to-text", FAIL, str(e), "add GROQ_API_KEY to .env")]
    if choice == "mlx":
        model = cfg.get("transcribe.mlx_model", "mlx-community/whisper-large-v3-turbo")
        cache = Path.home() / ".cache" / "huggingface" / "hub" / ("models--" + model.replace("/", "--"))
        if cache.exists():
            return [("speech-to-text", OK, f"local Whisper, model {model} downloaded", "")]
        return [("speech-to-text", WARN, f"local Whisper; {model} is not downloaded yet (~1.6 GB)",
                 "it downloads on the first clip - or run any `offline` job once before launch")]
    if choice == "groq":
        ok = bool(os.environ.get("GROQ_API_KEY"))
        return [("speech-to-text", OK if ok else FAIL, "Groq cloud Whisper" + ("" if ok else ": no GROQ_API_KEY"),
                 "" if ok else "add GROQ_API_KEY to .env")]
    return [("speech-to-text", OK, choice, "")]


def check_voice(cfg: Config, work_dir: Path) -> list[tuple]:
    from .edit.voiceover import synthesize

    if cfg.get("voice.provider", "edge") == "none":
        return [("AI voice", WARN, "voice.provider is none - own-channel clips will fail the originality check", "")]
    spoken = synthesize("Setup check", "en", cfg, work_dir)
    if spoken:
        return [("AI voice", OK, f"Edge TTS works ({spoken[1]:.1f}s test line)", "")]
    return [("AI voice", FAIL, "could not reach the text-to-speech service", "check the internet connection")]


def check_telegram(cfg: Config, api=None) -> list[tuple]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return [("Telegram bot", WARN, "not set up (optional)", "docs/SETUP.md section 7")]
    from .notify.telegram import TelegramAPI, TelegramBot

    try:
        api = api or TelegramAPI(token)
        me = api.call("getMe")
        bot = TelegramBot(cfg, api, log=lambda *_: None)
        if bot.chat_id is None:
            return [("Telegram bot", WARN, f"@{me.get('username')} works but is not paired",
                     "send it: /start <dashboard token>")]
        return [("Telegram bot", OK, f"@{me.get('username')} works and is paired", "")]
    except Exception as e:
        return [("Telegram bot", FAIL, f"token rejected: {str(e)[:120]}", "copy the token from @BotFather again")]


def check_youtube(cfg: Config) -> list[tuple]:
    from .publish import youtube

    if not youtube.enabled(cfg):
        return [("YouTube uploads", OK, "export mode - you post YouTube by hand (normal until the API audit)", "")]
    out = []
    if not cfg.get("publish.youtube.audited", False):
        out.append(("YouTube uploads", WARN, "API mode is on but audited is false - nothing will upload",
                    "set audited: true only after Google approves the audit"))
    for language in ("en", "hinglish"):
        has = youtube.token_path(cfg, language).exists()
        out.append((f"YouTube login ({language})", OK if has else WARN, "connected" if has else "not connected",
                    "" if has else f"python -m clipstudio youtube-login --language {language}"))
    return out


def check_other_routes(cfg: Config) -> list[tuple]:
    from .publish import instagram, tiktok

    out = []
    if tiktok.enabled(cfg):
        for language in ("en", "hinglish"):
            has = tiktok.token_path(cfg, language).exists()
            out.append((f"TikTok drafts ({language})", OK if has else WARN, "connected" if has else "not connected",
                        "" if has else f"python -m clipstudio tiktok-login --language {language}"))
    else:
        out.append(("TikTok", OK, "export mode - you post TikTok by hand (drafts route off)", ""))
    if instagram.enabled(cfg):
        for language in ("en", "hinglish"):
            try:
                instagram.credentials(language)
                out.append((f"Instagram ({language})", OK, "token and user id set", ""))
            except instagram.InstagramError as e:
                out.append((f"Instagram ({language})", WARN, str(e), "docs/SETUP.md section 8"))
    else:
        out.append(("Instagram", OK, "export mode - you post Reels by hand (API route off)", ""))
    return out


def check_disk_and_assets(cfg: Config) -> list[tuple]:
    from .maintenance import disk_free_gb

    free = disk_free_gb(cfg)
    need = float(cfg.get("watch.min_free_gb", 3)) * 2
    out = [("disk space", OK if free >= need else WARN, f"{free} GB free",
            "" if free >= need else "free some space: python -m clipstudio cleanup, or delete old files")]
    emoji = list((cfg.root / "assets" / "emoji").glob("*.png"))
    out.append(("emoji images", OK if emoji else WARN, f"{len(emoji)} found", "" if emoji else "assets/emoji is empty"))
    fonts = [f for f in cfg.get("edit.captions.fonts", []) if Path(f).exists()]
    out.append(("caption fonts", OK if fonts else WARN, fonts[0] if fonts else "none of the configured fonts exist",
                "" if fonts else "install fonts-dejavu-core (Linux) or add a .ttf path in config.yaml"))
    return out


def check_profile_and_accounts(cfg: Config, conn) -> list[tuple]:
    profile = load_profile(cfg)
    name = cfg.get("profile", "general")
    detail = ("any livestream - each stream uses its own game's profile" if name == "general"
              else f"{name}: {profile.get('name')} only (Twitch category '{profile.get('twitch_category')}')")
    out = [("game profile", OK, detail, "")]
    accounts = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    out.append(("posting accounts", OK if accounts else WARN, f"{accounts} added",
                "" if accounts else "add them in the dashboard's Accounts tab (warm-up limits need them)"))
    return out


def run_checks(cfg: Config, conn, network: bool = True) -> list[dict]:
    from .dashboard.app import get_token

    results: list[tuple] = []
    results += check_tools(cfg)
    if network:
        results += check_anthropic(cfg)
        results += check_twitch(cfg, load_profile(cfg))
        results += check_voice(cfg, cfg.path("paths.work", "data/work") / "doctor")
        results += check_telegram(cfg)
    results += check_transcription(cfg)
    results += check_youtube(cfg)
    results += check_other_routes(cfg)
    results += check_disk_and_assets(cfg)
    results += check_profile_and_accounts(cfg, conn)
    get_token(cfg)                                   # make sure the dashboard token exists
    results.append(("platform", OK, f"{platform.system()} {platform.machine()}, Python {platform.python_version()}", ""))
    return [{"check": c, "status": s, "detail": d, "fix": f} for c, s, d, f in results]


def print_report(results: list[dict]) -> int:
    marks = {OK: "\033[32m OK \033[0m", WARN: "\033[33mWARN\033[0m", FAIL: "\033[31mFAIL\033[0m"}
    if not os.isatty(1):
        marks = {OK: " OK ", WARN: "WARN", FAIL: "FAIL"}
    width = max(len(r["check"]) for r in results)
    for r in results:
        line = f"[{marks[r['status']]}] {r['check']:<{width}}  {r['detail']}"
        if r["fix"]:
            line += f"\n       {'':<{width}}  -> {r['fix']}"
        print(line)
    fails = sum(r["status"] == FAIL for r in results)
    warns = sum(r["status"] == WARN for r in results)
    print(f"\n{fails} problem(s), {warns} warning(s)" + (" - ready to go." if not fails else ""))
    return 1 if fails else 0

