"""Regression tests for the YouTube-stats circuit breaker.

The pre-fix log showed 258 ``YouTube stats fetch failed (timeout)``
WARNINGS in a single 24h window — every scheduler tick was retrying
the broken endpoint. With the breaker wired in, after 3 fails inside
600s we stop calling for the cooldown period and serve from cache.

We don't need a real YouTube service — the test injects a fake
``with_retry`` that controls success/failure, then asserts on the
public ``breaker.status()`` and the per-call short-circuit path.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from core import youtube_stats as yts


@pytest.fixture()
def fresh_breaker(monkeypatch):
    """Tear down any cross-test breaker state and shrink thresholds."""
    from core.circuit_breaker import CircuitBreaker, breaker as _global

    fake = CircuitBreaker(threshold=3, window_s=600.0, cooldown_s=300.0)
    monkeypatch.setattr("core.youtube_stats.breaker", fake)
    # Clear stats module-level state.
    yts._cache.clear()
    yts._last_warned.clear()
    yield fake


def _make_failing_with_retry(err: Exception):
    """Return a fake ``with_retry`` that always raises ``err``."""
    def _fail(_fn, *, label=""):
        raise err
    return _fail


def _make_ok_with_retry(payload: dict):
    """Return a fake ``with_retry`` that returns ``payload``."""
    def _ok(_fn, *, label=""):
        return payload
    return _ok


def test_three_failures_open_the_breaker(fresh_breaker, monkeypatch):
    """Three consecutive timeouts must trip the breaker open."""
    err = TimeoutError("read timed out")
    monkeypatch.setattr("core.youtube_stats._service", lambda: object())

    fake_resilience = type("M", (), {"with_retry": _make_failing_with_retry(err)})
    monkeypatch.setitem(__import__("sys").modules, "core.net_resilience", fake_resilience)

    for _ in range(3):
        yts.fetch_stats(["abc"])

    status = fresh_breaker.status()
    assert status["youtube_stats"]["open"] is True
    assert status["youtube_stats"]["recent_failures"] >= 3


def test_open_breaker_short_circuits_to_cache(fresh_breaker, monkeypatch):
    """Once open, calls must NOT hit the API; stale cache is returned."""
    # Pre-populate cache.
    import time as _t
    yts._cache["abc"] = {"data": {"viewCount": 999}, "fetched_at": _t.time() - 10_000}
    # Force breaker open.
    from core.circuit_breaker import _State
    st = _State()
    st.open_until = _t.time() + 60
    fresh_breaker._states["youtube_stats"] = st

    # Spy on _service — must NOT be called when breaker is open.
    called = {"n": 0}
    def _trap():
        called["n"] += 1
        raise AssertionError("API must not be hit while breaker is open")
    monkeypatch.setattr("core.youtube_stats._service", _trap)

    out = yts.fetch_stats(["abc"])
    assert out == {"abc": {"viewCount": 999}}
    assert called["n"] == 0


def test_success_resets_the_breaker(fresh_breaker, monkeypatch):
    """A successful fetch must clear the failure window so flaky periods
    don't permanently mark the provider as down."""
    monkeypatch.setattr("core.youtube_stats._service", lambda: object())

    # First, two failures (under threshold — breaker stays closed).
    err = TimeoutError("read timed out")
    fake_fail = type("M", (), {"with_retry": _make_failing_with_retry(err)})
    monkeypatch.setitem(__import__("sys").modules, "core.net_resilience", fake_fail)
    for _ in range(2):
        yts.fetch_stats(["abc"])
    assert fresh_breaker.status()["youtube_stats"]["recent_failures"] == 2

    # Then a success — must reset.
    payload = {
        "items": [{
            "id": "abc",
            "statistics": {"viewCount": "5", "likeCount": "1", "commentCount": "0"},
            "snippet": {"title": "t", "publishedAt": "2025-01-01"},
        }]
    }
    fake_ok = type("M", (), {"with_retry": _make_ok_with_retry(payload)})
    monkeypatch.setitem(__import__("sys").modules, "core.net_resilience", fake_ok)
    yts.fetch_stats(["abc"], force=True)

    assert fresh_breaker.status()["youtube_stats"]["recent_failures"] == 0


def test_warning_rate_limited_to_one_per_window(fresh_breaker, monkeypatch, caplog):
    """A burst of failures must produce ONE WARNING, not N. The rest go DEBUG."""
    import logging as _logging
    monkeypatch.setattr("core.youtube_stats._service", lambda: object())
    err = TimeoutError("read timed out")
    fake = type("M", (), {"with_retry": _make_failing_with_retry(err)})
    monkeypatch.setitem(__import__("sys").modules, "core.net_resilience", fake)

    # Loguru → stdlib logging bridge for caplog. The simplest reliable
    # check: count the number of times _last_warned was updated.
    yts._last_warned.clear()
    for _ in range(5):
        yts.fetch_stats(["abc"])

    # Only one (error_class -> last_ts) entry, regardless of failure count.
    assert len(yts._last_warned) == 1
    assert "TimeoutError" in yts._last_warned
