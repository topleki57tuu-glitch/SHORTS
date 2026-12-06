"""Tests for core.trend_nowcast scoring."""
import pytest

from core import trend_nowcast


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(trend_nowcast, "LOG_PATH", tmp_path / "tn.yaml")
    yield


def test_slope_short_series():
    assert trend_nowcast._slope([5.0]) == 0.0


def test_slope_constant_zero():
    assert trend_nowcast._slope([5.0, 5.0, 5.0, 5.0]) == 0.0


def test_slope_rising_positive():
    s = trend_nowcast._slope([1.0, 2.0, 3.0, 4.0, 5.0])
    assert s > 0


def test_slope_falling_negative():
    s = trend_nowcast._slope([5.0, 4.0, 3.0, 2.0, 1.0])
    assert s < 0


def test_slope_normalised_bounds():
    # Should clamp to roughly [-1, 1].
    s = trend_nowcast._slope([1.0, 100.0, 10000.0])
    assert -1.0 <= s <= 1.0


def test_score_returns_band(monkeypatch):
    monkeypatch.setattr(trend_nowcast, "_search_velocity", lambda t: 0.8)
    monkeypatch.setattr(trend_nowcast, "_social_velocity", lambda t: 0.6)
    monkeypatch.setattr(trend_nowcast, "_vertical_momentum", lambda n: 0.5)
    out = trend_nowcast.score("AI tools", niche="tech")
    assert out["band"] == "rising"
    assert out["momentum"] > 0.4


def test_score_fading_band(monkeypatch):
    monkeypatch.setattr(trend_nowcast, "_search_velocity", lambda t: -0.6)
    monkeypatch.setattr(trend_nowcast, "_social_velocity", lambda t: -0.5)
    monkeypatch.setattr(trend_nowcast, "_vertical_momentum", lambda n: -0.4)
    out = trend_nowcast.score("dying meme")
    assert out["band"] == "fading"


def test_score_stable_band(monkeypatch):
    monkeypatch.setattr(trend_nowcast, "_search_velocity", lambda t: 0.05)
    monkeypatch.setattr(trend_nowcast, "_social_velocity", lambda t: -0.05)
    monkeypatch.setattr(trend_nowcast, "_vertical_momentum", lambda n: 0.0)
    out = trend_nowcast.score("steady topic")
    assert out["band"] == "stable"


def test_snapshot_persists(monkeypatch):
    monkeypatch.setattr(trend_nowcast, "_search_velocity", lambda t: 0.0)
    monkeypatch.setattr(trend_nowcast, "_social_velocity", lambda t: 0.0)
    monkeypatch.setattr(trend_nowcast, "_vertical_momentum", lambda n: 0.0)
    out = trend_nowcast.snapshot(["a", "b", "c"])
    assert len(out) == 3
    loaded = trend_nowcast.load()
    assert len(loaded.get("scores") or []) == 3
