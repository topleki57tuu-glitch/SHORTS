"""Smoke tests for core.publish_timing."""

import datetime as _dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import publish_timing  # noqa: E402


def test_parse_windows_default_when_empty(monkeypatch):
    monkeypatch.setattr(publish_timing.settings, "PUBLISH_PEAK_WINDOWS", "")
    # Suppress learned windows so the test exercises the config-default path.
    monkeypatch.setattr(
        "core.publish_timing_learner.load_learned_windows", lambda: []
    )
    wins = publish_timing._parse_windows()
    assert wins == [(_dt.time(18, 0), _dt.time(22, 0))]


def test_parse_windows_multiple(monkeypatch):
    monkeypatch.setattr(publish_timing.settings, "PUBLISH_PEAK_WINDOWS", "08:00-10:00,18:00-22:00")
    monkeypatch.setattr(
        "core.publish_timing_learner.load_learned_windows", lambda: []
    )
    wins = publish_timing._parse_windows()
    assert (_dt.time(8, 0), _dt.time(10, 0)) in wins
    assert (_dt.time(18, 0), _dt.time(22, 0)) in wins


def test_in_window_basic():
    wins = [(_dt.time(8, 0), _dt.time(10, 0))]
    inside = _dt.datetime(2026, 1, 1, 8, 30)
    outside = _dt.datetime(2026, 1, 1, 11, 0)
    assert publish_timing._in_window(inside, wins) is True
    assert publish_timing._in_window(outside, wins) is False


def test_in_window_overnight():
    """Window that crosses midnight, e.g. 22:00-02:00."""
    wins = [(_dt.time(22, 0), _dt.time(2, 0))]
    night = _dt.datetime(2026, 1, 1, 23, 30)
    early = _dt.datetime(2026, 1, 1, 1, 0)
    midday = _dt.datetime(2026, 1, 1, 12, 0)
    assert publish_timing._in_window(night, wins) is True
    assert publish_timing._in_window(early, wins) is True
    assert publish_timing._in_window(midday, wins) is False


def test_tz_fallback_to_utc(monkeypatch):
    monkeypatch.setattr(publish_timing.settings, "PUBLISH_TIMEZONE", "Mars/Olympus")
    tz = publish_timing._tz()
    assert tz == _dt.timezone.utc
