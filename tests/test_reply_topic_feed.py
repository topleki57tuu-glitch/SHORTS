"""Tests for core.reply_topic_feed similarity filter."""
from core import reply_topic_feed


def test_too_similar_detects_duplicate():
    assert reply_topic_feed._is_too_similar(
        "How to use ChatGPT for code review",
        ["how to use chatgpt for code reviews"],
    ) is True


def test_too_similar_distinct_ok():
    assert reply_topic_feed._is_too_similar(
        "Best Python libraries for ML",
        ["JavaScript frameworks comparison"],
    ) is False


def test_too_similar_empty_candidate():
    assert reply_topic_feed._is_too_similar("", ["anything"]) is True


def test_too_similar_empty_existing():
    assert reply_topic_feed._is_too_similar("New topic", []) is False


# -----------------------------------------------------------------------------
# Regression: feed_once must consume dicts from peek_next, not strings.
#
# Pre-fix the function did ``candidates.append(nxt)`` then later
# ``cand.lower()``, raising ``'dict' object has no attribute 'lower'``
# 30+ times/day in production. The fix unpacks ``topic`` and
# ``source_comment_id`` from the dict.
# -----------------------------------------------------------------------------

def test_feed_once_handles_dict_from_peek_next(monkeypatch, tmp_path):
    """``peek_next`` returns dicts. Feeding raw dicts into the queue
    used to crash with AttributeError. This test fails on the old
    implementation."""
    queue = [
        {"topic": "Best Rust libraries 2026",
         "source_comment_id": "c1", "used": False},
        {"topic": "Why Go beats Java",
         "source_comment_id": "c2", "used": False},
        None,  # exhausted
    ]
    marked: list[str] = []
    monkeypatch.setattr(
        reply_topic_feed.comment_topics, "peek_next",
        lambda: queue.pop(0) if queue else None,
    )
    monkeypatch.setattr(
        reply_topic_feed.comment_topics, "mark_used",
        lambda src_id: marked.append(src_id),
    )
    monkeypatch.setattr(
        reply_topic_feed, "_recent_topics",
        lambda window_days=14: [],
    )
    monkeypatch.setattr(
        reply_topic_feed, "brand_evaluate",
        lambda txt: {"safe": True, "score": 1.0},
    )

    captured_topics: list[str] = []

    class _Q:
        def filter(self, *a, **kw): return self
        def distinct(self): return self
        def all(self): return []

    class _S:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def query(self, *a, **kw): return _Q()
        def add(self, row): captured_topics.append(row.topic)
        def commit(self): pass

    from contextlib import contextmanager
    @contextmanager
    def _gs(): yield _S()
    monkeypatch.setattr(reply_topic_feed.db, "get_session", _gs)

    inserted = reply_topic_feed.feed_once(batch=5)

    assert inserted == 2
    assert captured_topics == ["Best Rust libraries 2026", "Why Go beats Java"]
    assert marked == ["c1", "c2"]


def test_feed_once_skips_dict_with_missing_source_id(monkeypatch):
    """Defensive: a dict without ``source_comment_id`` would otherwise
    re-peek the same row forever (peek_next is non-destructive)."""
    bad = {"topic": "Some topic", "used": False}
    calls = {"n": 0}
    def _peek():
        calls["n"] += 1
        return bad if calls["n"] < 100 else None
    monkeypatch.setattr(reply_topic_feed.comment_topics, "peek_next", _peek)
    monkeypatch.setattr(reply_topic_feed.comment_topics, "mark_used",
                        lambda *a, **kw: None)

    inserted = reply_topic_feed.feed_once(batch=3)

    assert inserted == 0
    assert calls["n"] <= 2  # bailed out, did NOT loop forever
