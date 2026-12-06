"""Tests for core.ab_hook_length bandit."""
import random

import pytest

from core import ab_hook_length


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(ab_hook_length, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_pick_returns_valid_bucket():
    random.seed(0)
    b = ab_hook_length.pick()
    assert b in ab_hook_length._buckets()


def test_bucket_seconds_conversion():
    assert ab_hook_length.bucket_seconds(18) == 1.8
    assert ab_hook_length.bucket_seconds(32) == 3.2


def test_record_outcome_accumulates():
    ab_hook_length.record_outcome(22, retention_first_3s=70.0)
    ab_hook_length.record_outcome(22, retention_first_3s=80.0)
    log = ab_hook_length._load_log()
    slot = log["buckets"]["22"]
    assert slot["n"] == 2
    assert slot["retention_sum"] == 150.0


def test_refresh_weights_normalises():
    ab_hook_length.record_outcome(15, retention_first_3s=40.0)
    ab_hook_length.record_outcome(22, retention_first_3s=80.0)
    weights = ab_hook_length.refresh_weights()
    assert weights["22"] > weights["15"]
    assert all(0.1 <= w <= 1.0 for w in weights.values())


def test_pick_greedy_after_refresh(monkeypatch):
    ab_hook_length.record_outcome(22, retention_first_3s=90.0)
    ab_hook_length.record_outcome(15, retention_first_3s=10.0)
    ab_hook_length.refresh_weights()
    # With epsilon=0 → pure greedy → must pick 22.
    monkeypatch.setattr(random, "random", lambda: 0.99)
    b = ab_hook_length.pick(epsilon=0.0)
    assert b == 22


def test_prompt_fragment_includes_seconds():
    frag = ab_hook_length.prompt_fragment(22)
    assert "2.2" in frag
    assert "слов" in frag
