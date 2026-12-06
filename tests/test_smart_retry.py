"""Tests for core.smart_retry classifier + backoff."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from core import smart_retry


def test_classify_quota():
    assert smart_retry.classify("youtube quota exceeded for today") == "quota"
    assert smart_retry.classify("dailyLimitExceeded: please retry") == "quota"


def test_classify_permanent():
    assert smart_retry.classify("HTTP 401 unauthorized") == "permanent"
    assert smart_retry.classify("invalidArgument: bad title") == "permanent"
    assert smart_retry.classify("brand_safe blocked: dangerous content") == "permanent"
    assert smart_retry.classify("budget_guard: DAILY cap exceeded") == "permanent"


def test_classify_transient():
    assert smart_retry.classify("HTTP 503 service unavailable") == "transient"
    assert smart_retry.classify("connection timeout") == "transient"
    assert smart_retry.classify("HTTP 429 too many requests") == "transient"


def test_classify_unknown():
    assert smart_retry.classify(None) == "unknown"
    assert smart_retry.classify("something weird") == "unknown"


def test_backoff_increases_with_attempt():
    d1 = smart_retry.backoff_seconds(1)
    d2 = smart_retry.backoff_seconds(2)
    d3 = smart_retry.backoff_seconds(3)
    # Despite jitter, average should grow (1, 2, 4 base × 60).
    assert d1 < d3
    # Bounded by MAX.
    assert smart_retry.backoff_seconds(20) <= smart_retry.MAX_DELAY_SEC * 1.3


def test_next_run_at_quota_defers_to_tomorrow():
    now = datetime(2025, 6, 1, 14, 0, 0, tzinfo=timezone.utc)
    nxt = smart_retry.next_run_at(attempt=1, error="quota exceeded", now=now)
    assert nxt is not None
    assert nxt.date() > now.date()
    assert nxt.hour == 0


def test_next_run_at_permanent_returns_none():
    assert smart_retry.next_run_at(attempt=1, error="HTTP 401 unauthorized") is None


def test_next_run_at_transient_uses_backoff():
    now = datetime.now(timezone.utc)
    nxt = smart_retry.next_run_at(attempt=2, error="HTTP 503", now=now)
    assert nxt is not None
    assert nxt > now
    assert (nxt - now).total_seconds() >= 60   # ≥ base × 2 - jitter


def test_apply_permanent_marks_failed():
    task = SimpleNamespace(id=1, retry_count=0, status="running", run_after=None)
    kind = smart_retry.apply(task, error="HTTP 401")
    assert kind == "permanent"
    assert task.status == "failed"


def test_apply_transient_sets_run_after():
    task = SimpleNamespace(id=2, retry_count=1, status="running", run_after=None)
    kind = smart_retry.apply(task, error="connection timeout")
    assert kind == "transient"
    assert task.status == "pending"
    assert task.run_after is not None
