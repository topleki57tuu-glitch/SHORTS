"""Tests for core.anomaly_detector statistical helpers."""
import pytest

from core import anomaly_detector


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(anomaly_detector, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_zscore_too_few_samples_returns_none():
    assert anomaly_detector._zscore(0.5, [0.4, 0.5]) is None


def test_zscore_zero_variance_returns_none():
    assert anomaly_detector._zscore(0.5, [0.5] * 10) is None


def test_zscore_normal_value():
    z = anomaly_detector._zscore(0.5, [0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
    # 0.5 from constant 0.1 → +inf-ish but variance=0 → None.
    assert z is None


def test_zscore_outlier_positive():
    base = [0.1, 0.12, 0.08, 0.11, 0.09, 0.10, 0.11, 0.10]
    z = anomaly_detector._zscore(0.5, base)
    assert z is not None
    assert z > 3.0


def test_record_alerts_persists():
    anomaly_detector._record_alerts([{"metric": "x", "z_score": 3.5}])
    log = anomaly_detector._load_log()
    assert len(log["alerts"]) == 1
    assert log["alerts"][0]["items"][0]["metric"] == "x"


def test_record_alerts_empty_noop():
    anomaly_detector._record_alerts([])
    log = anomaly_detector._load_log()
    assert log["alerts"] == []
