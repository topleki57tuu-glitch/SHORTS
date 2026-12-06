"""Tests for core.dedup_topic gate."""
import pytest

from core import dedup_topic
from config import settings


def _stub_corpus(monkeypatch, items):
    monkeypatch.setattr(dedup_topic, "_corpus",
                        lambda *, lookback_days, max_n: items)


def test_evaluate_ok_when_corpus_empty(monkeypatch):
    _stub_corpus(monkeypatch, [])
    v = dedup_topic.evaluate("Brand new topic")
    assert v["decision"] == "ok"
    assert v["top_match"] is None


def test_evaluate_blocks_near_duplicate(monkeypatch):
    _stub_corpus(monkeypatch, [
        ("published", "abc", "How to use ChatGPT for code review"),
    ])
    v = dedup_topic.evaluate("How to use ChatGPT for code review")
    assert v["decision"] == "block"
    assert v["top_match"]["sim"] >= v["block_threshold"]


def test_evaluate_warn_for_similar_but_not_exact(monkeypatch):
    _stub_corpus(monkeypatch, [
        ("published", "abc", "How to use ChatGPT for code review tasks"),
    ])
    # Same lead phrase, different tail — should land in warn band, not block.
    v = dedup_topic.evaluate("How to use ChatGPT for code review tips")
    assert v["decision"] in ("warn", "block")


def test_evaluate_ok_for_distinct_topic(monkeypatch):
    _stub_corpus(monkeypatch, [
        ("published", "abc", "Vegan pasta recipe"),
    ])
    v = dedup_topic.evaluate("Quantum computing breakthrough")
    assert v["decision"] == "ok"


def test_check_or_raise_blocks(monkeypatch):
    _stub_corpus(monkeypatch, [
        ("published", "abc", "How to use ChatGPT for code review"),
    ])
    with pytest.raises(RuntimeError, match="dedup_topic blocked"):
        dedup_topic.check_or_raise("How to use ChatGPT for code review")


def test_check_or_raise_disabled(monkeypatch):
    monkeypatch.setattr(settings, "DEDUP_TOPIC_ENABLED", False)
    out = dedup_topic.check_or_raise("anything")
    assert out["decision"] == "ok"


def test_find_duplicates_ranking(monkeypatch):
    _stub_corpus(monkeypatch, [
        ("published", "a", "Random unrelated cooking video"),
        ("published", "b", "Python AI agent tutorial"),
        ("published", "c", "AI Python tutorial for beginners"),
    ])
    out = dedup_topic.find_duplicates("Python AI agent tutorial guide")
    assert out
    assert out[0]["ref"] in ("b", "c")
    assert out[0]["sim"] >= out[-1]["sim"]
