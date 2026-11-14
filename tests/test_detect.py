"""Unit tests for chat-spike detection and candidate picking."""
from clipstudio.core.config import load_profile
from clipstudio.core.models import ChatMessage
from clipstudio.detect import chat_spike, scorer


def quiet_chat(seconds):
    """Two regulars, one message every 2.5 s."""
    return [ChatMessage(t * 2.5, f"regular{t % 2}", "hello") for t in range(int(seconds / 2.5))]


def test_hype_words_match_whole_words_only(cfg):
    moods, clip_calls = chat_spike.build_matchers(load_profile(cfg))
    assert moods["funny"].search("LOL!!")
    assert not moods["funny"].search("lollipop")
    assert moods["shock"].search("bro NO WAY that happened")       # phrases work too
    assert clip_calls.search("someone CLIP THAT")
    assert not clip_calls.search("paperclip")


def test_spike_of_unique_chatters_scores_high(cfg):
    moods, clip_calls = chat_spike.build_matchers(load_profile(cfg))
    chat = quiet_chat(100) + [ChatMessage(60 + i * 0.1, f"viewer{i}", "LMAO clip it") for i in range(30)]
    buckets = chat_spike.bucket_chat(chat, 5, 100, moods, clip_calls)
    z = chat_spike.chat_scores(buckets, 24, 4, 1.0, 0.5, 1.5)
    spike = z[12]                                   # the bucket starting at 60 s
    assert spike > 10
    assert spike == max(z)
    assert buckets[12]["clip_calls"] == 30


def test_one_spammer_is_not_a_spike(cfg):
    moods, clip_calls = chat_spike.build_matchers(load_profile(cfg))
    chat = quiet_chat(100) + [ChatMessage(60 + i * 0.1, "spammer", "LMAO LMAO LMAO") for i in range(40)]
    buckets = chat_spike.bucket_chat(chat, 5, 100, moods, clip_calls)
    z = chat_spike.chat_scores(buckets, 24, 4, 1.0, 0.5, 1.5)
    assert max(z) < 3                               # 40 messages, but only one extra person


def test_no_score_before_there_is_a_baseline():
    z = chat_spike.rolling_z([0, 50, 2, 2, 2, 2, 2], baseline_buckets=24, min_buckets=4, min_std=1.0)
    assert z[:4] == [0.0, 0.0, 0.0, 0.0]


def test_candidates_respect_cooldown_and_threshold(cfg):
    scores = [0.0] * 40
    scores[10], scores[11], scores[30] = 8.0, 7.0, 5.0     # 50 s, 55 s (too close), 150 s
    scores[20] = 2.0                                        # below threshold
    flat = [0.0] * 40
    cands = scorer.find_candidates(scores, scores, flat, [], duration=200, cfg=cfg)
    assert [c.signals["bucket_t"] for c in cands] == [50.0, 150.0]
    first = cands[0]
    assert first.start < first.peak < first.end
    assert first.end - first.peak <= cfg.get("detect.post_roll_seconds") + 0.01


def test_audio_peak_refines_the_moment_time(cfg):
    scores = [0.0] * 20
    scores[10] = 6.0                                        # chat peaks at 50 s...
    audio = [0.0] * 20
    audio[9] = 5.0                                          # ...but the scream was at 45-50 s
    cands = scorer.find_candidates(scores, scores, audio, [], duration=100, cfg=cfg)
    assert cands[0].peak == 47.5
