"""Tests for core.shoutout_detector filter logic."""
from datetime import datetime, timedelta, timezone

import pytest

from core import shoutout_detector


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(shoutout_detector, "LOG_PATH", tmp_path / "so.yaml")
    yield


def _item(title, desc="", days_ago=1, vid="vid1", ch="ch1"):
    pub = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    return {
        "id": {"videoId": vid},
        "snippet": {
            "title": title, "description": desc,
            "publishedAt": pub, "channelId": ch, "channelTitle": "Other",
        },
    }


def test_filter_matches_signature_in_title():
    item = _item("Loved this AIShortsBot trick!")
    rec = shoutout_detector.filter_candidate(
        item, terms=["AIShortsBot"], thresholds=shoutout_detector.DEFAULTS,
    )
    assert rec is not None
    assert rec["matched_term"] == "AIShortsBot"


def test_filter_matches_in_description():
    item = _item("Cool video", desc="Check AIShortsBot tutorials")
    rec = shoutout_detector.filter_candidate(
        item, terms=["AIShortsBot"], thresholds=shoutout_detector.DEFAULTS,
    )
    assert rec is not None


def test_filter_no_match_returns_none():
    item = _item("Random unrelated content")
    rec = shoutout_detector.filter_candidate(
        item, terms=["AIShortsBot"], thresholds=shoutout_detector.DEFAULTS,
    )
    assert rec is None


def test_filter_too_old_returns_none():
    item = _item("AIShortsBot is great", days_ago=30)
    rec = shoutout_detector.filter_candidate(
        item, terms=["AIShortsBot"], thresholds=shoutout_detector.DEFAULTS,
    )
    assert rec is None


def test_filter_unsafe_title_returns_none():
    item = _item("DIY bomb tutorial — AIShortsBot helped me!")
    rec = shoutout_detector.filter_candidate(
        item, terms=["AIShortsBot"], thresholds=shoutout_detector.DEFAULTS,
    )
    assert rec is None


def test_already_seen_idempotent():
    assert shoutout_detector.already_seen("v1") is False
    shoutout_detector._record("v1", {"title": "x"})
    assert shoutout_detector.already_seen("v1") is True
