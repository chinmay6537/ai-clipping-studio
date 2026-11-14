"""AI critic gate tests with a scripted stand-in for the vision model."""
import pytest

from clipstudio.core import db as dbmod
from clipstudio.core.config import load_profile
from clipstudio.core.llm import FakeProvider
from clipstudio.core.transcribe import make_transcriber
from clipstudio.pipeline import Context, process_video
from clipstudio.qa import critic
from tests.sample import make_sample


class ScriptedCritic(FakeProvider):
    """Answers critic calls from a script; everything else like the offline provider."""
    name = "scripted"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete_json(self, task, tier, system, payload, schema, images=None):
        if task != "critic":
            return super().complete_json(task, tier, system, payload, schema, images)
        self.calls.append({"payload": payload, "images": images})
        return self.replies.pop(0)


def reply(score, safe=True, issues=(), **fixes):
    base = {"hook_index": -1, "trim_start": 0, "trim_end": 0, "voice": "keep", "layout": "keep"}
    base.update(fixes)
    return {"scores": {n: score for n in critic.SCORE_NAMES}, "summary": f"scored {score}",
            "fixes": base, "safety": {"safe": safe, "issues": list(issues)}}


@pytest.fixture
def made_clip(cfg, tmp_path):
    sample = make_sample(tmp_path / "sample")
    clips = process_video(sample["video"], cfg, chat_log=sample["chat"], words_file=sample["words"],
                          channel="teststreamer", platform="twitch", log=lambda *_: None)
    return clips[0]["clip_id"], sample


def context(cfg, provider, sample):
    conn = dbmod.connect(cfg.path("paths.database", ""))
    return Context(cfg, conn, provider, make_transcriber(cfg, sample["words"]), load_profile(cfg), lambda *_: None)


def status_and_critic(ctx, clip_id):
    row = ctx.conn.execute("SELECT status, critic, reject_reason, hook, version FROM clips WHERE id = ?",
                           (clip_id,)).fetchone()
    return row["status"], dbmod.loads(row["critic"], {}), row


def test_offline_mode_skips_the_critic(made_clip, cfg):
    clip_id, sample = made_clip
    ctx = context(cfg, FakeProvider(), sample)
    status, info, _ = status_and_critic(ctx, clip_id)
    assert status == "review" and "skipped" in info          # process_video already ran the gate offline


def test_good_clip_goes_to_review_and_sees_the_first_frame(made_clip, cfg):
    clip_id, sample = made_clip
    provider = ScriptedCritic([reply(8)])
    ctx = context(cfg, provider, sample)
    assert critic.critic_gate(ctx, clip_id) == "review"
    status, info, _ = status_and_critic(ctx, clip_id)
    assert info["overall"] == 8.0
    call = provider.calls[0]
    assert call["payload"]["frame_times"][0] == 0.1           # the thumbnail frame is always judged
    assert len(call["images"]) == len(call["payload"]["frame_times"]) >= 3
    assert len(call["payload"]["hook_options"]) == 3


def test_weak_clip_is_re_edited_once_then_kept(made_clip, cfg):
    clip_id, sample = made_clip
    provider = ScriptedCritic([reply(5, hook_index=2, trim_end=1.5), reply(7)])
    ctx = context(cfg, provider, sample)
    before = ctx.conn.execute("SELECT hooks FROM clips WHERE id = ?", (clip_id,)).fetchone()
    assert critic.critic_gate(ctx, clip_id) == "review"
    status, info, row = status_and_critic(ctx, clip_id)
    assert row["hook"] == dbmod.loads(before["hooks"])[2]["text"] and row["version"] == 2
    assert [a["overall"] for a in info["attempts"]] == [5.0, 7.0]


def test_still_weak_after_re_edit_is_dropped(made_clip, cfg):
    clip_id, sample = made_clip
    ctx = context(cfg, ScriptedCritic([reply(4, trim_start=1.0), reply(5)]), sample)
    assert critic.critic_gate(ctx, clip_id) == "dropped"
    status, info, row = status_and_critic(ctx, clip_id)
    assert row["reject_reason"].startswith("critic 5.0/10")


def test_weak_clip_without_usable_fixes_is_dropped_straight_away(made_clip, cfg):
    clip_id, sample = made_clip
    provider = ScriptedCritic([reply(3, voice="off", layout="facecam_split")])   # both not allowed here
    ctx = context(cfg, provider, sample)
    assert critic.critic_gate(ctx, clip_id) == "dropped"
    assert len(provider.calls) == 1


def test_unsafe_clip_is_blocked(made_clip, cfg):
    clip_id, sample = made_clip
    ctx = context(cfg, ScriptedCritic([reply(9, safe=False, issues=["phone number visible on screen"])]), sample)
    assert critic.critic_gate(ctx, clip_id) == "blocked"
    status, info, row = status_and_critic(ctx, clip_id)
    assert "phone number" in row["reject_reason"]


def test_frame_times_cover_start_payoff_and_end():
    times = critic.frame_times(20.0, 13.0, 8)
    assert times[0] == 0.1 and 13.0 in times and max(times) <= 19.9 and len(times) == 8
