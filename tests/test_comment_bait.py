"""Tests for core.comment_bait bandit."""
import random

import pytest

from core import comment_bait


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(comment_bait, "POOL_PATH", tmp_path / "pool.yaml")
    monkeypatch.setattr(comment_bait, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_pick_returns_text_ru():
    random.seed(0)
    bait = comment_bait.pick(duration_s=30.0, lang="ru")
    assert bait is not None
    assert isinstance(bait["text"], str)
    assert len(bait["text"]) > 5
    assert bait["id"]


def test_pick_returns_text_en():
    random.seed(0)
    bait = comment_bait.pick(duration_s=30.0, lang="en")
    assert bait is not None
    assert bait["text"]


def test_pick_filters_by_duration():
    # Force a low duration; long-form-only baits filtered out.
    eligible_ids = set()
    for _ in range(100):
        random.seed(_)
        b = comment_bait.pick(duration_s=10.0, lang="ru", epsilon=1.0)
        if b:
            eligible_ids.add(b["id"])
    # `more_examples` requires 22s — must be excluded.
    assert "more_examples" not in eligible_ids


def test_record_impression_and_credit():
    comment_bait.record_impression("vote_two", video_id="v1")
    comment_bait.credit("vote_two", replies=5, views=1000)
    log = comment_bait._load_log()
    bucket = log["impressions"]["vote_two"]
    assert bucket["shown"] == 1
    assert bucket["replies"] == 5
    assert bucket["views"] == 1000


def test_refresh_weights_uses_reply_rate():
    comment_bait.credit("vote_two", replies=30, views=1000)   # 3% rate
    comment_bait.credit("rate_1_to_10", replies=1, views=1000)  # 0.1% rate
    weights = comment_bait.refresh_weights()
    assert weights["vote_two"] > weights["rate_1_to_10"]


def test_prompt_fragment_includes_text():
    bait = {"id": "x", "text": "Голосуй!"}
    frag = comment_bait.prompt_fragment(bait)
    assert "Голосуй!" in frag


def test_prompt_fragment_none_returns_empty():
    assert comment_bait.prompt_fragment(None) == ""
