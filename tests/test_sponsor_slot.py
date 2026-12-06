"""Tests for core.sponsor_slot evaluator."""
from types import SimpleNamespace

from core import sponsor_slot


def _video(views=10000, retention=60.0, likes=500, script="clean educational content"):
    return SimpleNamespace(
        external_id="abc",
        topic="AI",
        views=views,
        avg_view_pct=retention,
        likes=likes,
        script=script,
    )


def test_eligible_video_passes_all_checks():
    r = sponsor_slot.evaluate_video(_video())
    assert r["ready"] is True
    assert all(r["checks"].values())


def test_low_views_fails():
    r = sponsor_slot.evaluate_video(_video(views=100))
    assert r["ready"] is False
    assert r["checks"]["views"] is False


def test_low_retention_fails():
    r = sponsor_slot.evaluate_video(_video(retention=20.0))
    assert r["ready"] is False
    assert r["checks"]["retention"] is False


def test_low_engagement_fails():
    # 10k views, only 50 likes → 0.5% engagement.
    r = sponsor_slot.evaluate_video(_video(likes=50))
    assert r["ready"] is False
    assert r["checks"]["engagement"] is False


def test_brand_unsafe_fails():
    r = sponsor_slot.evaluate_video(_video(
        script="DIY bomb tutorial step by step"
    ))
    assert r["ready"] is False
    assert r["checks"]["brand_safe"] is False
