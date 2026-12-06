"""
Regression tests for ``core.vlm_calibrator``.

Pin the auto-calibration contract:

* Cold start: until ``MIN_SAMPLES`` videos in a bucket, the
  threshold equals the static operator-set floor.
* After accumulation: threshold = max(static_floor, p5 of scores).
* Calibrator never returns LOOSER than the operator's static value.
* Rolling window caps at ``ROLLING_WINDOW`` so a config change
  isn't dragged forever by stale scores.
* Per-bucket isolation: scores from "educational" don't pollute
  the "entertainment" threshold.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_storage(tmp_path, monkeypatch):
    from core import vlm_calibrator as vc
    monkeypatch.setattr(vc, "_PATH", tmp_path / "vlm_calibration.yaml")
    yield


def _stub_settings(monkeypatch, threshold: float):
    from unittest.mock import MagicMock
    fake = MagicMock(spec=[])
    fake.VLM_JUDGE_BLOCK_THRESHOLD = threshold
    monkeypatch.setattr("config.settings", fake)


# ─── Cold start ────────────────────────────────────────────────────────────

def test_cold_start_returns_static_floor(monkeypatch):
    """Until MIN_SAMPLES are collected, the static operator value
    is the active threshold — no surprises."""
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.4)
    # Record fewer than MIN_SAMPLES scores — even very high ones.
    for s in [0.95, 0.92, 0.94, 0.91, 0.93]:
        vc.record_score(score=s, bucket="educational")
    # Threshold still the static floor.
    assert vc.threshold_for("educational") == 0.4


def test_unknown_bucket_returns_static_floor(monkeypatch):
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.35)
    assert vc.threshold_for("brand_new_niche") == 0.35


# ─── Calibrated path ────────────────────────────────────────────────────────

def test_threshold_tightens_above_static_when_scores_high(monkeypatch):
    """If a bucket consistently scores 0.7+, the p5 will exceed the
    static 0.4 floor — calibrator tightens the threshold."""
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.4)

    # 12 scores all in the 0.7-0.9 range → p5 is well above 0.4.
    for s in [0.75, 0.80, 0.78, 0.82, 0.71, 0.85, 0.88, 0.79,
               0.90, 0.83, 0.77, 0.81]:
        vc.record_score(score=s, bucket="educational")

    t = vc.threshold_for("educational")
    assert t > 0.4
    assert t < 0.75  # p5 of high scores ≈ 0.71-0.73, well below max


def test_threshold_never_below_static_floor(monkeypatch):
    """If a niche scores systematically low (gpt-4o-mini is harsh on
    technical content), the calibrator must NOT loosen below the
    operator's static value — that's the safety contract."""
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.5)

    # 12 low scores; p5 would suggest threshold ≈ 0.20 — still
    # the static 0.5 must win.
    for s in [0.18, 0.22, 0.25, 0.31, 0.28, 0.20,
               0.33, 0.27, 0.19, 0.30, 0.24, 0.21]:
        vc.record_score(score=s, bucket="tutorial")

    assert vc.threshold_for("tutorial") == 0.5


# ─── Bucket isolation ──────────────────────────────────────────────────────

def test_buckets_are_isolated(monkeypatch):
    """Scores in 'educational' must not influence 'entertainment'."""
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.0)

    # 12 high-scoring educational videos.
    for s in [0.80, 0.85, 0.79, 0.82, 0.88, 0.81,
               0.83, 0.86, 0.84, 0.87, 0.78, 0.89]:
        vc.record_score(score=s, bucket="educational")
    # 12 low-scoring entertainment videos.
    for s in [0.30, 0.35, 0.28, 0.32, 0.38, 0.31,
               0.33, 0.36, 0.34, 0.37, 0.29, 0.39]:
        vc.record_score(score=s, bucket="entertainment")

    t_edu = vc.threshold_for("educational")
    t_ent = vc.threshold_for("entertainment")
    assert t_edu > t_ent
    assert t_edu > 0.7   # high-bucket tightens
    assert t_ent < 0.4   # low-bucket stays loose


# ─── Rolling window ────────────────────────────────────────────────────────

def test_rolling_window_drops_old_scores(monkeypatch):
    """When >ROLLING_WINDOW scores are recorded, the oldest must
    be evicted — so a config change isn't dragged by stale data."""
    from core import vlm_calibrator as vc

    _stub_settings(monkeypatch, 0.0)

    # First batch: high scores
    for _ in range(vc.ROLLING_WINDOW):
        vc.record_score(score=0.90, bucket="x")
    # Now drop in many low scores — should evict the highs.
    for _ in range(vc.ROLLING_WINDOW):
        vc.record_score(score=0.20, bucket="x")

    d = vc._load()
    scores = d["buckets"]["x"]["scores"]
    assert len(scores) <= vc.ROLLING_WINDOW
    assert all(s == 0.20 for s in scores)


# ─── Defensive ─────────────────────────────────────────────────────────────

def test_invalid_score_ignored(monkeypatch):
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.0)
    vc.record_score(score=1.5, bucket="x")     # > 1
    vc.record_score(score=-0.1, bucket="x")    # < 0
    d = vc._load()
    assert d["buckets"].get("x") is None or not d["buckets"]["x"]["scores"]


def test_missing_bucket_uses_global(monkeypatch):
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.4)
    vc.record_score(score=0.7)  # bucket=None → "global"
    d = vc._load()
    assert "global" in d["buckets"]


def test_stats_returns_per_bucket_summary(monkeypatch):
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.0)
    for s in [0.6, 0.7, 0.8]:
        vc.record_score(score=s, bucket="educational")
    s = vc.stats()
    assert "buckets" in s
    edu = s["buckets"]["educational"]
    assert edu["n_samples"] == 3
    assert edu["min"] == 0.6
    assert edu["max"] == 0.8
    assert edu["mean"] == 0.7


def test_save_load_roundtrip(monkeypatch):
    from core import vlm_calibrator as vc
    _stub_settings(monkeypatch, 0.0)
    for i in range(15):
        vc.record_score(score=0.5 + i * 0.01, bucket="educational")
    # Re-load fresh — values must persist exactly.
    d = vc._load()
    assert d["buckets"]["educational"]["n_samples"] == 15
    assert d["buckets"]["educational"]["p5_threshold"] is not None
