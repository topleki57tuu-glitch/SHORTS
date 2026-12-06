"""Tests for core.view_predictor regression."""
import pytest

from core import view_predictor


def test_solve_identity():
    A = [[1.0, 0.0], [0.0, 1.0]]
    b = [3.0, 5.0]
    x = view_predictor._solve(A, b)
    assert x == [3.0, 5.0]


def test_solve_singular_returns_none():
    A = [[1.0, 2.0], [2.0, 4.0]]
    b = [1.0, 2.0]
    assert view_predictor._solve(A, b) is None


def test_fit_lsq_recovers_known_weights():
    # y = 2 + 3*x1 + 0*x2
    rows = [
        [1.0, 0.0, 0.0],
        [1.0, 1.0, 1.0],
        [1.0, 2.0, 0.0],
        [1.0, 3.0, 2.0],
        [1.0, 4.0, 1.0],
    ]
    y = [2.0, 5.0, 8.0, 11.0, 14.0]
    w = view_predictor._fit_lsq(rows, y)
    assert w is not None
    assert abs(w[0] - 2.0) < 1e-6
    assert abs(w[1] - 3.0) < 1e-6
    assert abs(w[2]) < 1e-6


def test_predict_falls_back_to_niche_when_no_weights(monkeypatch, tmp_path):
    monkeypatch.setattr(view_predictor, "WEIGHTS_PATH", tmp_path / "w.yaml")
    monkeypatch.setattr(view_predictor, "_niche_avg_views", lambda *a, **k: 1500.0)
    monkeypatch.setattr(view_predictor, "_hook_score", lambda b: 0.5)
    monkeypatch.setattr(view_predictor, "_trend_momentum", lambda t: 0.0)
    monkeypatch.setattr(view_predictor, "_dedup_novelty", lambda t: 1.0)
    monkeypatch.setattr(view_predictor, "_persona_strength", lambda: 1.0)
    pred = view_predictor.predict(topic="Anything", format_type="educational")
    assert pred == 1500.0


def test_featurise_shape():
    feats = view_predictor.featurise(topic="X", format_type="educational",
                                      hook_bucket=22)
    assert len(feats) == len(view_predictor.FEATURE_NAMES)
    assert feats[0] == 1.0   # bias


def test_predict_never_negative(monkeypatch, tmp_path):
    monkeypatch.setattr(view_predictor, "WEIGHTS_PATH", tmp_path / "w.yaml")
    # Force everything to zero.
    monkeypatch.setattr(view_predictor, "_niche_avg_views", lambda *a, **k: 0.0)
    monkeypatch.setattr(view_predictor, "_hook_score", lambda b: 0.0)
    monkeypatch.setattr(view_predictor, "_trend_momentum", lambda t: 0.0)
    monkeypatch.setattr(view_predictor, "_dedup_novelty", lambda t: 0.0)
    monkeypatch.setattr(view_predictor, "_persona_strength", lambda: 0.0)
    pred = view_predictor.predict(topic="X")
    assert pred >= 0.0
