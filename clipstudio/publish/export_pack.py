"""Export pack: everything needed to post a clip by hand in about a minute.

    out/export/2026-11-19/clip_00012_en/
        clip_00012_en.mp4
        youtube.txt  tiktok.txt  instagram.txt  x.txt
        CHECKLIST.txt
    out/export/2026-11-19/clip_00012_en.zip      (one download for the phone)

The studio is fully useful with zero platform API approvals: you post from
your phone with the platform's own app (TikTok drafts / native posting is
also the safest route for the account).
"""
from __future__ import annotations

import shutil
import time
import zipfile
from pathlib import Path

from ..core.config import Config

CHECKLIST = """POSTING CHECKLIST - clip {clip_id} ({language})
{line}
1. Post from the platform's own app on your phone (TikTok: upload, finish in the app).
2. Paste the matching .txt file as the caption (YouTube: first line is the title).
3. {ai_label}
4. Pin the comment at the end of each .txt file.
5. Copy each post's link back into the dashboard ("Mark posted").
6. Never post this same file to a second account on the same platform.
{campaign}"""


def build(cfg: Config, clip: dict, texts: dict, campaign=None) -> Path:
    """Writes the export pack for one approved clip. Returns the zip path."""
    day = time.strftime("%Y-%m-%d")
    name = f"clip_{clip['id']:05d}_{clip['language']}"
    folder = cfg.path("paths.export", "out/export") / day / name
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(clip["path"], folder / f"{name}.mp4")

    for platform, t in texts.items():
        parts = []
        if t.get("title"):
            parts.append(t["title"])
        parts.append(t["text"])
        if t.get("pinned_comment"):
            parts.append(f"--- pinned comment ---\n{t['pinned_comment']}")
        (folder / f"{platform}.txt").write_text("\n\n".join(parts) + "\n", encoding="utf-8")

    ai_label = ("This clip has an AI voiceover: turn ON the platform's AI-generated content label."
                if clip.get("voice") else "No AI voice in this clip - no AI label needed.")
    campaign_text = ""
    if campaign is not None:
        campaign_text = (f"\nCAMPAIGN: {campaign.name} ({campaign.marketplace or 'campaign'})\n"
                         f"- Submit each post link on the campaign page right after posting.\n"
                         f"- Required tags/text are already in the captions - do not remove them.\n"
                         f"- Allowed platforms: {', '.join(campaign.allowed_platforms) or 'any'}\n")
    (folder / "CHECKLIST.txt").write_text(CHECKLIST.format(
        clip_id=clip["id"], language=clip["language"], line="-" * 40, ai_label=ai_label,
        campaign=campaign_text), encoding="utf-8")

    zip_path = folder.parent / f"{name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as z:   # mp4 is already compressed
        for f in sorted(folder.iterdir()):
            z.write(f, f"{name}/{f.name}")
    return zip_path
