"""Writer: title, caption, hashtags and a pinned-comment question per clip,
then the final text for each platform.

Two steps:
  1. write_metadata()  - once per clip, by the cheap AI model, grounded in
                         the same facts as the hook (offline: a simple template)
  2. platform_texts()  - at export time, per platform: adds the streamer
                         credit, the AI-voice disclosure and any campaign's
                         required text/tags, and fits each platform's limits.
                         Required parts are never cut; optional hashtags go first.
"""
from __future__ import annotations

from ..core.config import Config
from ..core.llm import LLMError

SYSTEM = """You write the post text for a short gaming clip. You get JSON facts about the clip and its hook.
Write:
- title: max 70 characters, says what happens, creates curiosity, completely true to the clip
- caption: 1-2 short sentences for TikTok / Instagram, conversational
- hashtags: 3-6 relevant hashtags WITHOUT the # sign, most specific first (choose from the suggestions
  when they fit; never use unrelated trending tags)
- question: one short question for a pinned comment that invites replies
Use only the given facts. No clickbait that the clip does not deliver. No emoji in the title.
language "en" = English; "hinglish" = Hindi in Roman letters mixed with English. Reply with JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "caption": {"type": "string"},
                   "hashtags": {"type": "array", "items": {"type": "string"}}, "question": {"type": "string"}},
    "required": ["title", "caption", "hashtags", "question"],
    "additionalProperties": False,
}

QUESTIONS = {"en": "Would you have done the same?", "hinglish": "Tum hote toh kya karte?"}
PLATFORMS = ("youtube", "tiktok", "instagram", "x")


def clean_tag(tag: str) -> str:
    return "".join(ch for ch in tag.strip().lstrip("#") if ch.isalnum() or ch == "_")


def write_metadata(facts: dict, hook_text: str, language: str, profile: dict, provider, cfg: Config) -> dict:
    """Returns {"title", "caption", "hashtags", "question"} for one clip."""
    suggestions = (profile.get("hashtags", {}) or {}).get(language, [])
    fallback = {"title": (hook_text or facts.get("title") or "Wait for it")[:70],
                "caption": facts.get("title") or hook_text or "",
                "hashtags": suggestions[:4], "question": QUESTIONS.get(language, QUESTIONS["en"])}
    if provider.name == "fake":
        return fallback
    try:
        out = provider.complete_json("write_metadata", "cheap", SYSTEM,
                                     dict(facts, hook=hook_text, hashtag_suggestions=suggestions), SCHEMA)
    except LLMError:
        return fallback
    tags = [clean_tag(t) for t in out.get("hashtags", []) if clean_tag(t)]
    return {"title": (out.get("title") or fallback["title"]).strip()[:100],
            "caption": (out.get("caption") or fallback["caption"]).strip(),
            "hashtags": tags[:6] or fallback["hashtags"],
            "question": (out.get("question") or fallback["question"]).strip()}


def _fit(required_parts: list[str], caption: str, tags: list[str], limit: int, joiner: str = "\n\n") -> str:
    """Builds caption + required parts + hashtags within `limit` characters.
    Drops hashtags from the end first, then shortens the caption. Required
    parts (credit, disclosure, campaign text/tags) are never removed."""
    tags = list(tags)
    while True:
        tag_line = " ".join(f"#{t}" for t in tags)
        text = joiner.join(part for part in [caption, *required_parts, tag_line] if part)
        if len(text) <= limit:
            return text
        if tags:
            tags.pop()
        elif len(caption) > 3:
            over = len(text) - limit
            caption = caption[:max(0, len(caption) - over - 1)].rstrip() + "…"
        else:
            return text                         # required parts alone are too long; QA will flag it


def platform_texts(meta: dict, platforms: list[str], credit: str, voice_used: bool, language: str,
                   cfg: Config, campaign=None) -> dict:
    """Final text for each platform: {"youtube": {"title", "text"}, "tiktok": {"text"}, ...}."""
    disclosure = ""
    if voice_used:
        disclosure = (cfg.get("publish.ai_disclosure", {}) or {}).get(language, "Voiceover is AI-generated.")
    credit_line = f"Credit: {credit}" if credit else ""
    campaign_parts, campaign_tags = [], []
    if campaign is not None:
        if campaign.required_text:
            campaign_parts.append(campaign.required_text)
        if campaign.required_mentions:
            campaign_parts.append(" ".join(m if m.startswith("@") else f"@{m}" for m in campaign.required_mentions))
        campaign_tags = [clean_tag(t) for t in campaign.required_tags if clean_tag(t)]
    required_tag_line = " ".join(f"#{t}" for t in campaign_tags)
    optional = [t for t in meta.get("hashtags", []) if t.lower() not in {c.lower() for c in campaign_tags}]
    limits = cfg.get("publish.limits", {}) or {}
    max_tags = cfg.get("publish.max_hashtags", {}) or {}

    def required(*extra: str) -> list[str]:
        return [p for p in [credit_line, disclosure, *campaign_parts, required_tag_line, *extra] if p]

    out = {}
    for platform in platforms:
        limit = int(limits.get(platform, 2200))
        tags = optional[:int(max_tags.get(platform, 5))]
        if platform == "youtube":
            title = meta.get("title", "")
            if "#shorts" not in title.lower() and len(title) + 8 <= 100:
                title = f"{title} #Shorts"
            out[platform] = {"title": title[:100],
                             "text": _fit(required(), meta.get("caption", ""), tags, limit)}
        elif platform == "x":
            out[platform] = {"text": _fit(required(), meta.get("title", ""), tags, limit, joiner="\n")}
        else:
            out[platform] = {"text": _fit(required(), meta.get("caption", ""), tags, limit)}
        out[platform]["pinned_comment"] = meta.get("question", "")
    return out
