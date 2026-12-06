"""Unit tests for core.circuit_breaker."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.circuit_breaker import CircuitBreaker  # noqa: E402


def test_starts_closed():
    cb = CircuitBreaker()
    assert cb.is_open("pexels") is False


def test_opens_after_threshold():
    cb = CircuitBreaker(threshold=3, window_s=10, cooldown_s=60)
    cb.record_failure("pexels")
    cb.record_failure("pexels")
    assert cb.is_open("pexels") is False  # below threshold
    cb.record_failure("pexels")
    assert cb.is_open("pexels") is True  # at threshold


def test_success_resets():
    cb = CircuitBreaker(threshold=2, window_s=10, cooldown_s=60)
    cb.record_failure("p")
    cb.record_failure("p")
    assert cb.is_open("p") is True
    cb.record_success("p")
    assert cb.is_open("p") is False


def test_window_expires_old_failures():
    cb = CircuitBreaker(threshold=3, window_s=0.05, cooldown_s=60)
    cb.record_failure("p")
    cb.record_failure("p")
    time.sleep(0.1)  # past window
    cb.record_failure("p")
    # Old fails dropped, only 1 fresh -> still closed.
    assert cb.is_open("p") is False


def test_cooldown_passes():
    cb = CircuitBreaker(threshold=2, window_s=10, cooldown_s=0.05)
    cb.record_failure("p")
    cb.record_failure("p")
    assert cb.is_open("p") is True
    time.sleep(0.1)
    assert cb.is_open("p") is False


def test_isolated_keys():
    cb = CircuitBreaker(threshold=2, window_s=10, cooldown_s=60)
    cb.record_failure("pexels")
    cb.record_failure("pexels")
    assert cb.is_open("pexels") is True
    assert cb.is_open("pixabay") is False  # separate key, separate state


def test_status_snapshot_shape():
    cb = CircuitBreaker(threshold=2, window_s=10, cooldown_s=60)
    cb.record_failure("pexels")
    s = cb.status()
    assert "pexels" in s
    assert s["pexels"]["recent_failures"] == 1
    assert s["pexels"]["open"] is False
