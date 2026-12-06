"""Unit tests for core.cost_tracker."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import cost_tracker as ct  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(ct, "LOG_PATH", tmp_path / "cost_log.yaml")
    ct.set_current_video(None)
    yield
    ct.set_current_video(None)


def test_track_llm_records_usd():
    usd = ct.track_llm(prompt_tokens=1000, completion_tokens=500,
                       model="gpt-4o-mini", video_id=7)
    assert usd > 0
    d = ct._load()
    assert len(d["entries"]) == 1
    e = d["entries"][0]
    assert e["video_id"] == 7
    assert e["kind"] == "llm"
    assert e["prompt_tokens"] == 1000
    assert e["completion_tokens"] == 500


def test_track_uses_ambient_video_id():
    ct.set_current_video(42)
    ct.track_llm(prompt_tokens=100, completion_tokens=20, model="x")
    e = ct._load()["entries"][0]
    assert e["video_id"] == 42


def test_track_tts_records_chars():
    usd = ct.track_tts(chars=2500, provider="gemini", video_id=1)
    assert usd >= 0  # Gemini free-tier price is 0 in default PRICING
    e = ct._load()["entries"][0]
    assert e["chars"] == 2500
    assert e["provider"] == "gemini"


def test_track_youtube_quota():
    ct.track_youtube_quota(units=1600, op="videos.insert", video_id=9)
    e = ct._load()["entries"][0]
    assert e["units"] == 1600
    assert e["op"] == "videos.insert"


def test_track_image():
    ct.track_image(n=3, provider="dalle", video_id=2)
    e = ct._load()["entries"][0]
    assert e["n"] == 3
    assert e["usd"] > 0


def test_summary_aggregates_per_kind_and_video():
    ct.track_llm(prompt_tokens=1000, completion_tokens=500,
                 model="m", video_id=1)
    ct.track_llm(prompt_tokens=500, completion_tokens=200,
                 model="m", video_id=2)
    ct.track_tts(chars=1000, provider="gemini", video_id=1)
    ct.track_youtube_quota(units=1600, op="videos.insert", video_id=2)
    s = ct.summary(days=7)
    assert s["videos_tracked"] == 2
    assert "llm" in s["by_kind"]
    assert s["by_kind"]["llm"]["calls"] == 2
    assert s["youtube_quota_units"] == 1600
    assert s["total_usd"] > 0
    assert 1 in s["by_video"]
    assert 2 in s["by_video"]


def test_summary_empty_returns_zero():
    s = ct.summary(days=7)
    assert s["total_usd"] == 0.0
    assert s["videos_tracked"] == 0


def test_summary_excludes_old_entries(monkeypatch):
    ct.track_llm(prompt_tokens=1000, completion_tokens=0, model="m", video_id=1)
    # Backdate entry by 30 days.
    d = ct._load()
    d["entries"][0]["ts"] = int(d["entries"][0]["ts"]) - 30 * 86400
    ct._save(d)
    s = ct.summary(days=7)
    assert s["total_usd"] == 0.0


def test_daily_burn_groups_by_day():
    ct.track_llm(prompt_tokens=1000, completion_tokens=500, model="m", video_id=1)
    ct.track_llm(prompt_tokens=2000, completion_tokens=100, model="m", video_id=1)
    days = ct.daily_burn(days=14)
    assert len(days) == 1
    assert days[0]["usd"] > 0


def test_pricing_zero_for_unknown_provider():
    usd = ct.track_tts(chars=100, provider="unknownprov", video_id=1)
    assert usd == 0.0
