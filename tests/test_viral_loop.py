"""Tests for core.viral_loop early-virality detection."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core import viral_loop


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(viral_loop, "LOG_PATH", tmp_path / "vl.yaml")
    yield


def _v(*, age_h, views, retention, comments):
    return SimpleNamespace(
        external_id="abc",
        topic="AI",
        format_type="educational",
        published_at=datetime.now(timezone.utc) - timedelta(hours=age_h),
        views=views,
        avg_view_pct=retention,
        comments_count=comments,
    )


def test_is_viral_true_for_strong_video():
    v = _v(age_h=4, views=2000, retention=60.0, comments=20)
    assert viral_loop.is_viral(v) is True


def test_is_viral_false_too_young():
    v = _v(age_h=0.2, views=2000, retention=60.0, comments=20)
    assert viral_loop.is_viral(v) is False


def test_is_viral_false_too_old():
    v = _v(age_h=24, views=2000, retention=60.0, comments=20)
    assert viral_loop.is_viral(v) is False


def test_is_viral_false_low_views():
    v = _v(age_h=4, views=100, retention=60.0, comments=20)
    assert viral_loop.is_viral(v) is False


def test_is_viral_false_low_retention():
    v = _v(age_h=4, views=2000, retention=20.0, comments=20)
    assert viral_loop.is_viral(v) is False


def test_is_viral_false_low_comments():
    v = _v(age_h=4, views=2000, retention=60.0, comments=0)
    assert viral_loop.is_viral(v) is False


def test_already_chained_idempotent():
    assert viral_loop.already_chained("xyz") is False
    viral_loop._record_chain("xyz", ["topic A"])
    assert viral_loop.already_chained("xyz") is True


def test_no_published_at_returns_false():
    v = SimpleNamespace(
        external_id="x", topic="t", format_type="x",
        published_at=None, views=1000, avg_view_pct=60, comments_count=10,
    )
    assert viral_loop.is_viral(v) is False
