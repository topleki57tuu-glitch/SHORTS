"""Tests for core.channel_trailer scheduler logic."""
from datetime import datetime, timedelta, timezone

import pytest

from core import channel_trailer


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(channel_trailer, "LOG_PATH", tmp_path / "ct.yaml")
    monkeypatch.setattr(channel_trailer, "TRAILERS_DIR", tmp_path / "trailers")
    yield


def test_is_refresh_due_initially_true():
    assert channel_trailer.is_refresh_due() is True


def test_is_refresh_due_false_when_recent():
    log = channel_trailer._load_log()
    log.setdefault("refreshes", []).append({
        "at": datetime.now(timezone.utc).isoformat(),
        "out_path": "x.mp4", "picks": [],
    })
    channel_trailer._save_log(log)
    assert channel_trailer.is_refresh_due(min_days=25) is False


def test_is_refresh_due_true_when_stale():
    log = channel_trailer._load_log()
    log.setdefault("refreshes", []).append({
        "at": (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(),
        "out_path": "x.mp4", "picks": [],
    })
    channel_trailer._save_log(log)
    assert channel_trailer.is_refresh_due(min_days=25) is True


def test_last_refresh_at_returns_none_when_empty():
    assert channel_trailer.last_refresh_at() is None
