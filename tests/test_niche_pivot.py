"""Tests for core.niche_pivot percent-change + detection logic."""
from core import niche_pivot


def test_pct_change_zero_old():
    assert niche_pivot._pct_change(100, 0) == 0.0


def test_pct_change_negative():
    assert niche_pivot._pct_change(70, 100) == -30.0


def test_pct_change_positive():
    assert niche_pivot._pct_change(150, 100) == 50.0


def test_aggregate_empty():
    out = niche_pivot._aggregate([])
    assert out == {"n": 0, "views": 0.0, "retention": 0.0, "subs": 0.0}


def test_aggregate_basic():
    from types import SimpleNamespace
    vids = [
        SimpleNamespace(views=100, avg_view_pct=50.0, subs_gained=2),
        SimpleNamespace(views=200, avg_view_pct=60.0, subs_gained=4),
    ]
    a = niche_pivot._aggregate(vids)
    assert a["n"] == 2
    assert a["views"] == 150.0
    assert a["retention"] == 55.0
    assert a["subs"] == 3.0
