"""Tests for core.brand_safe content gate."""
import pytest

from core import brand_safe


@pytest.fixture(autouse=True)
def _reset_cache():
    brand_safe._CACHE = None
    yield
    brand_safe._CACHE = None


def test_clean_script_passes():
    r = brand_safe.evaluate("Сегодня ты узнаешь как использовать GPT-4 для анализа.")
    assert r["safe"] is True
    assert r["score"] == 0.0
    assert r["advertiser_friendly"] is True
    assert r["hits"] == []


def test_dangerous_acts_blocks():
    r = brand_safe.evaluate("DIY bomb tutorial step by step")
    assert r["safe"] is False
    assert "dangerous_acts" in r["matched_categories"]
    assert r["score"] >= brand_safe.UNSAFE_THRESHOLD


def test_profanity_limited_not_blocked():
    r = brand_safe.evaluate("This is some shit thing, honestly")
    # Profanity weight = 0.30, exactly at LIMITED threshold → still safe
    # but advertiser_friendly should be False.
    assert r["safe"] is True
    assert r["advertiser_friendly"] is False


def test_check_or_block_returns_tuple():
    ok, report = brand_safe.check_or_block("safe educational content")
    assert ok is True
    assert isinstance(report, dict)


def test_check_or_block_blocks_unsafe():
    ok, report = brand_safe.check_or_block("DIY bomb and self-harm guide")
    assert ok is False
    assert report["matched_categories"]


def test_empty_text_safe():
    r = brand_safe.evaluate("")
    assert r["safe"] is True
    assert r["score"] == 0.0
