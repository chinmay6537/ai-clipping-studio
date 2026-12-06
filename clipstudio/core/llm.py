"""AI provider layer. Every AI call in the studio goes through
`provider.complete_json(...)`, so swapping Claude for another provider
(Gemini, Groq, a local model) means writing one new class here.

Two tiers:
  "cheap"  -> Claude Haiku 5.5: scores every candidate window (text only)
  "strong" -> Claude Sonnet 5.5: final verdict on the shortlist, with frames
"""
from __future__ import annotations

import base64
import json
import os
import sqlite3

from . import db as dbmod
from .config import Config


class LLMError(RuntimeError):
    """Raised when an AI call fails in a way the pipeline should handle
    (refusal, cut-off reply, network problem)."""


class FakeProvider:
    """Offline stand-in that costs nothing. It answers from the detection
    numbers alone, so the whole pipeline (and the tests) run without a key.
    It is NOT smart - real clip quality needs the Claude provider."""

    name = "fake"

    def complete_json(self, task: str, tier: str, system: str, payload: dict,
                      schema: dict, images: list[bytes] | None = None) -> dict:
        signals = payload.get("signals", {})
        chat_z = float(signals.get("chat_z", 0))
        audio_z = float(signals.get("audio_z", 0))
        clip_calls = float(signals.get("clip_calls", 0))
        base = 35 + 8 * max(chat_z, 0) + 5 * max(audio_z, 0) + 6 * clip_calls
        score = max(0, min(100, round(base)))
        if task == "score_window":
            return {"score": score, "reason": "offline heuristic from chat and audio spikes"}
        if task == "judge_moment":
            # Moments picked from the transcript have no chat/audio numbers: trust their own score.
            score = max(score, int(payload.get("cheap_score") or 0))
            moods = signals.get("moods", {})
            mood = max(moods, key=moods.get) if moods else "hype"
            allowed = payload.get("moment_types") or ["funny_reaction"]
            hints = {"funny": ("funny", "troll", "npc", "chaos"), "shock": ("shock", "crash", "insane", "glitch", "scare"),
                     "hype": ("stunt", "ace", "clutch", "win", "skill"), "rage": ("rage", "whiff", "fail")}
            moment_type = next((t for hint in hints.get(mood, ()) for t in allowed if hint in t), allowed[0])
            return {
                "keep": score >= 50,
                "virality": score,
                "moment_type": moment_type,
                "why": "offline heuristic (no AI key configured)",
                "best_start": payload["window"]["start"],
                "best_end": payload["window"]["end"],
                "title": "Wait for it...",
                "facts": [],
            }
        if task == "find_facecam":
            return {"has_facecam": False, "x": 0, "y": 0, "w": 0, "h": 0}
        raise LLMError(f"FakeProvider does not know task '{task}'")


class ClaudeProvider:
    """Real calls to the Claude API through the official `anthropic` SDK."""

    name = "claude"

    def __init__(self, cfg: Config, conn: sqlite3.Connection | None = None):
        import anthropic  # imported here so offline runs do not need a key

        self.anthropic = anthropic
        self.client = anthropic.Anthropic()   # reads ANTHROPIC_API_KEY from the environment
        self.cfg = cfg
        self.conn = conn

    def _model_for(self, tier: str) -> str:
        cheap = self.cfg.get("llm.cheap_model", "claude-haiku-5-5")
        strong = self.cfg.get("llm.strong_model", "claude-sonnet-5-5")
        if tier != "strong":
            return cheap
        # Daily spend cap: once reached, the strong pass uses the cheap model.
        cap = float(self.cfg.get("llm.daily_cap_usd", 0) or 0)
        if cap and self.conn is not None and dbmod.spend_today_usd(self.conn) >= cap:
            return cheap
        return strong

    def complete_json(self, task: str, tier: str, system: str, payload: dict,
                      schema: dict, images: list[bytes] | None = None) -> dict:
        model = self._model_for(tier)
        strong = model == self.cfg.get("llm.strong_model", "claude-sonnet-5-5")

        # Frames first, then the JSON payload as text.
        content: list[dict] = []
        for jpeg in images or []:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii")}})
        content.append({"type": "text", "text": json.dumps(payload, ensure_ascii=False)})

        request = dict(
            model=model,
            max_tokens=int(self.cfg.get("llm.max_tokens", 8000)),
            # The instructions never change between calls, so mark them cacheable
            # (cached input is billed at a fraction of the normal price).
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_config={
                "effort": self.cfg.get("llm.effort", "low"),
                # Guarantees the reply is JSON matching `schema`.
                "format": {"type": "json_schema", "schema": schema},
            },
        )
        try:
            if strong and self.cfg.get("llm.refusal_fallback", True):
                # If Sonnet's safety filter declines (possible on violent game footage),
                # the API retries on a fallback model inside the same call.
                response = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
            else:
                response = self.client.messages.create(**request)
        except self.anthropic.RateLimitError as e:
            raise LLMError(f"Claude rate limit hit: {e.message}") from e
        except self.anthropic.APIStatusError as e:
            raise LLMError(f"Claude API error {e.status_code}: {e.message}") from e
        except self.anthropic.APIConnectionError as e:
            raise LLMError("Could not reach the Claude API (network problem)") from e

        self._log_usage(task, response)

        if response.stop_reason == "refusal":
            raise LLMError(f"Claude declined the request for task '{task}'")
        if response.stop_reason == "max_tokens":
            raise LLMError(f"Claude's reply for '{task}' was cut off; raise llm.max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise LLMError(f"Claude returned no text for task '{task}'")
        return json.loads(text)

    def _log_usage(self, task: str, response) -> None:
        """Stores token counts and cost so the dashboard can show real spend."""
        if self.conn is None:
            return
        usage = response.usage
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        prices = self.cfg.get(f"llm.prices.{response.model}", None) or {}
        cost = (usage.input_tokens * prices.get("input", 0)
                + usage.output_tokens * prices.get("output", 0)
                + cache_read * prices.get("cache_read", 0)) / 1_000_000
        dbmod.insert(self.conn, "llm_usage", task=task, model=response.model,
                     input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                     cache_read_tokens=cache_read, cost_usd=cost)


def make_provider(cfg: Config, conn: sqlite3.Connection | None = None):
    """Picks the provider named in config.yaml ('auto' = Claude if a key exists)."""
    choice = cfg.get("llm.provider", "auto")
    if choice == "auto":
        choice = "claude" if os.environ.get("ANTHROPIC_API_KEY") else "fake"
    if choice == "claude":
        return ClaudeProvider(cfg, conn)
    return FakeProvider()
