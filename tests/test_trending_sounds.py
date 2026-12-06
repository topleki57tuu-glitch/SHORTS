"""Unit tests for core.trending_sounds (CD)."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import trending_sounds as ts  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(ts, "CONFIG_PATH", tmp_path / "ts.yaml")
    yield


def test_not_trending_by_default():
    assert not ts.is_trending("foo.mp3")
    assert ts.boost_for("foo.mp3") == 1.0


def test_mark_trending_active():
    future = (date.today() + timedelta(days=3)).isoformat()
    ts.mark_trending("hot.mp3", future)
    assert ts.is_trending("hot.mp3")
    assert ts.boost_for("hot.mp3") == ts.BOOST_MULTIPLIER


def test_expired_entry_is_not_trending():
    past = (date.today() - timedelta(days=1)).isoformat()
    ts.mark_trending("stale.mp3", past)
    assert not ts.is_trending("stale.mp3")
    assert ts.boost_for("stale.mp3") == 1.0


def test_expire_stale_removes_old():
    past = (date.today() - timedelta(days=2)).isoformat()
    future = (date.today() + timedelta(days=5)).isoformat()
    ts.mark_trending("old.mp3", past)
    ts.mark_trending("new.mp3", future)
    removed = ts.expire_stale()
    assert removed == 1
    table = ts._load()["trending"]
    assert "new.mp3" in table
    assert "old.mp3" not in table


def test_basename_normalization():
    future = (date.today() + timedelta(days=1)).isoformat()
    ts.mark_trending("assets/music/path/file.mp3", future)
    # is_trending strips path → matches by basename.
    assert ts.is_trending("any/other/dir/file.mp3")
