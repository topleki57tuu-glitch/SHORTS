"""Tests for core.experiments — registry, assignment, evaluation."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import experiments


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(experiments, "STORE_PATH", tmp_path / "experiments.yaml")
    return tmp_path


# --------------- register ---------------

def test_register_creates_record(isolated_store):
    rec = experiments.register("cta_v1", variants=["follow", "comment"])
    assert rec["status"] == "running"
    assert rec["control"] == "follow"
    assert rec["winner"] is None


def test_register_idempotent(isolated_store):
    a = experiments.register("k", variants=["a", "b"])
    b = experiments.register("k", variants=["a", "b"])
    assert a == b


def test_register_warns_on_variant_change(isolated_store, caplog):
    experiments.register("k", variants=["a", "b"])
    with caplog.at_level("WARNING"):
        experiments.register("k", variants=["a", "c"])
    # Original is preserved.
    d = experiments._load()
    assert d["experiments"]["k"]["variants"] == ["a", "b"]


def test_register_rejects_too_few_variants(isolated_store):
    with pytest.raises(ValueError):
        experiments.register("k", variants=["only_one"])


def test_register_rejects_bad_control(isolated_store):
    with pytest.raises(ValueError):
        experiments.register("k", variants=["a", "b"], control="c")


# --------------- assign ---------------

def test_assign_returns_none_for_unknown_key(isolated_store):
    assert experiments.assign("missing", 1) is None


def test_assign_round_robin(isolated_store):
    experiments.register("k", variants=["a", "b", "c"])
    seen = [experiments.assign("k", i) for i in range(6)]
    # Each variant assigned exactly twice.
    assert seen.count("a") == 2
    assert seen.count("b") == 2
    assert seen.count("c") == 2


def test_assign_sticky_per_video(isolated_store):
    experiments.register("k", variants=["a", "b"])
    first = experiments.assign("k", 100)
    again = experiments.assign("k", 100)
    assert first == again


def test_assign_returns_winner_when_concluded(isolated_store):
    experiments.register("k", variants=["a", "b"])
    d = experiments._load()
    d["experiments"]["k"]["status"] = "concluded"
    d["experiments"]["k"]["winner"] = "b"
    experiments._save(d)
    # Even for fresh ids, always the winner.
    for i in range(5):
        assert experiments.assign("k", 1000 + i) == "b"


# --------------- evaluate ---------------

def _patch_db(rows):
    """rows: [(video_id, metric_value, views), ...]"""
    class _Q:
        def __init__(self, r): self._r = r
        def filter(self, *a, **kw): return self
        def all(self): return self._r
    class _Sess:
        def __init__(self, r): self._r = r
        def query(self, *a, **kw): return _Q(self._r)
        def __enter__(self): return self
        def __exit__(self, *a): return False
    class _DB:
        def __init__(self, r): self._r = r
        def get_session(self): return _Sess(self._r)
    return patch("core.db.db", _DB(rows))


def test_evaluate_no_assignments(isolated_store):
    experiments.register("k", variants=["a", "b"], min_samples=2)
    out = experiments.evaluate("k")
    assert out["status"] == "running"
    assert out["winner"] is None


def test_evaluate_below_min_samples_does_not_conclude(isolated_store):
    experiments.register("k", variants=["a", "b"], min_samples=3)
    # Assign 4 videos: 2 each.
    for i in (1, 2, 3, 4):
        experiments.assign("k", i)
    rows = [(1, 50.0, 100), (2, 60.0, 100), (3, 80.0, 100), (4, 85.0, 100)]
    with _patch_db(rows):
        out = experiments.evaluate("k")
    # Only 2 samples per variant; min was 3 → no conclude.
    assert out["status"] == "running"
    assert out["winner"] is None


def test_evaluate_concludes_when_variant_beats_control(isolated_store):
    experiments.register("k", variants=["a", "b"], control="a",
                         min_samples=2, lift_threshold_pct=10.0)
    for i in (1, 2, 3, 4):
        experiments.assign("k", i)
    # Assignments: 1->a, 2->b, 3->a, 4->b. b mean 80 vs a mean 50 → +60% lift.
    rows = [(1, 40.0, 100), (3, 60.0, 100), (2, 75.0, 100), (4, 85.0, 100)]
    with _patch_db(rows):
        out = experiments.evaluate("k")
    assert out["status"] == "concluded"
    assert out["winner"] == "b"
    # Subsequent assigns return the winner.
    assert experiments.assign("k", 999) == "b"


def test_evaluate_does_not_conclude_when_lift_below_threshold(isolated_store):
    experiments.register("k", variants=["a", "b"], control="a",
                         min_samples=2, lift_threshold_pct=20.0)
    for i in (1, 2, 3, 4):
        experiments.assign("k", i)
    # +5% only (50 vs 52.5)
    rows = [(1, 50.0, 100), (3, 50.0, 100), (2, 52.0, 100), (4, 53.0, 100)]
    with _patch_db(rows):
        out = experiments.evaluate("k")
    assert out["status"] == "running"
    assert out["winner"] is None


def test_evaluate_skips_low_view_videos(isolated_store):
    experiments.register("k", variants=["a", "b"], control="a",
                         min_samples=2)
    for i in (1, 2, 3, 4):
        experiments.assign("k", i)
    # Two of the rows have views < 50 → ignored, leaving only 1 sample per variant.
    rows = [(1, 50.0, 10), (3, 50.0, 100), (2, 90.0, 5), (4, 90.0, 100)]
    with _patch_db(rows):
        out = experiments.evaluate("k")
    # Below min_samples after filtering → no conclude.
    assert out["status"] == "running"


# --------------- list_status ---------------

def test_list_status_reports_all(isolated_store):
    experiments.register("k1", variants=["a", "b"])
    experiments.register("k2", variants=["x", "y", "z"])
    out = experiments.list_status()
    keys = {e["key"] for e in out["experiments"]}
    assert keys == {"k1", "k2"}
