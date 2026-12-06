"""Tests for core.revenue_tracker."""
from datetime import datetime, timedelta, timezone

import pytest

from core import revenue_tracker


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(revenue_tracker, "LOG_PATH", tmp_path / "rev.yaml")
    yield


def test_record_and_get():
    revenue_tracker.record("vid1", {
        "estimatedRevenue": 12.5, "monetizedPlaybacks": 1000,
        "playbackBasedCpm": 12.5, "cpm": 5.0, "topic": "AI"
    })
    row = revenue_tracker.get("vid1")
    assert row["estimatedRevenue"] == 12.5
    assert row["topic"] == "AI"
    assert "fetched_at" in row


def test_top_earners_sorted():
    for i in range(5):
        revenue_tracker.record(f"v{i}", {
            "estimatedRevenue": float(i),
            "monetizedPlaybacks": 100,
            "topic": f"t{i}",
        })
    top = revenue_tracker.top_earners(n=3)
    assert len(top) == 3
    assert top[0]["estimatedRevenue"] == 4.0
    assert top[1]["estimatedRevenue"] == 3.0


def test_top_earners_filters_by_age(monkeypatch):
    revenue_tracker.record("recent", {"estimatedRevenue": 5.0})
    # Manually backdate one entry beyond the window.
    data = revenue_tracker._load()
    data["videos"]["old"] = {
        "estimatedRevenue": 99.0,
        "fetched_at": (datetime.now(timezone.utc) - timedelta(days=60)).isoformat(),
    }
    revenue_tracker._save(data)
    top = revenue_tracker.top_earners(n=10, days=30)
    ids = {r.get("video_id") or "" for r in top}
    # Old entry filtered, recent retained.
    assert any(r["estimatedRevenue"] == 5.0 for r in top)
    assert not any(r["estimatedRevenue"] == 99.0 for r in top)


def test_get_unknown_returns_none():
    assert revenue_tracker.get("nope") is None
