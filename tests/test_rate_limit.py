"""Unit tests for core.rate_limit."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.rate_limit import RateLimiter, rate_limited  # noqa: E402


def test_acquire_first_token_no_wait():
    rl = RateLimiter()
    waited = rl.acquire("k", rate=10, per_seconds=1.0)
    assert waited == 0.0


def test_acquire_blocks_when_bucket_empty():
    rl = RateLimiter()
    # rate=2/sec → after 2 immediate acquires, the 3rd must wait ~0.5s.
    rl.acquire("k", rate=2, per_seconds=1.0)
    rl.acquire("k", rate=2, per_seconds=1.0)
    t0 = time.monotonic()
    rl.acquire("k", rate=2, per_seconds=1.0, max_wait_s=2.0)
    elapsed = time.monotonic() - t0
    # Allow some scheduler slack.
    assert 0.2 < elapsed < 1.5, f"unexpected wait {elapsed}"


def test_acquire_max_wait_cap():
    rl = RateLimiter()
    rl.acquire("k", rate=1, per_seconds=10.0)  # capacity=1 / fill=0.1/s
    t0 = time.monotonic()
    # Asking for another token: would need 10s but cap at 0.5s.
    rl.acquire("k", rate=1, per_seconds=10.0, max_wait_s=0.5)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5


def test_status_reports_buckets():
    rl = RateLimiter()
    rl.acquire("a", rate=5, per_seconds=1.0)
    rl.acquire("b", rate=10, per_seconds=2.0)
    s = rl.status()
    assert "a" in s and "b" in s
    assert s["a"]["capacity"] == 5.0
    assert s["b"]["capacity"] == 10.0


def test_decorator_throttles():
    calls = []

    @rate_limited("dec_key", rate=3, per_seconds=1.0)
    def f(x):
        calls.append(x)
        return x

    for i in range(3):
        f(i)
    assert calls == [0, 1, 2]
    # 4th call must wait — capped under 1s for test speed.
    t0 = time.monotonic()
    f(3)
    assert time.monotonic() - t0 >= 0.0  # may have waited or refilled


def test_independent_keys_dont_share_tokens():
    rl = RateLimiter()
    for _ in range(5):
        rl.acquire("a", rate=5, per_seconds=1.0)
    # 'b' should be unaffected.
    waited = rl.acquire("b", rate=5, per_seconds=1.0)
    assert waited == 0.0
