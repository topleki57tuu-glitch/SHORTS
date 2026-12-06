"""Tests for core.collab_finder."""
from core import collab_finder


def test_score_perfect_match():
    meta = {
        "channel_id": "x", "title": "TestCh",
        "subscriberCount": 5000,
        "niche_overlap_pct": 80.0,
        "engagement_pct": 6.0,
        "uploads_last_30d": 12,
    }
    r = collab_finder.score_channel(meta, our_subs=5000)
    assert r["fit_score"] == 1.0  # 0.40 + 0.25 + 0.20 + 0.15
    assert "size match" in " ".join(r["reasons"])


def test_score_size_band_outside():
    meta = {"channel_id": "x", "subscriberCount": 50_000_000,
            "niche_overlap_pct": 80.0, "engagement_pct": 6.0,
            "uploads_last_30d": 12}
    r = collab_finder.score_channel(meta, our_subs=1000)
    # No size-match credit (50000x bigger).
    assert all("size match" not in reason for reason in r["reasons"])
    assert r["fit_score"] < 1.0


def test_annotate_with_niche_no_titles():
    cands = [{"channel_id": "x"}]
    out = collab_finder.annotate_with_niche(cands)
    assert out[0]["niche_overlap_pct"] == 0.0


def test_annotate_with_niche_computes_pct(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "NICHE_KEYWORDS", ["AI", "Python"])
    cands = [{
        "channel_id": "x",
        "recent_titles": ["AI tools", "Python tricks", "Cooking 101", "Cars"],
    }]
    out = collab_finder.annotate_with_niche(cands)
    assert out[0]["niche_overlap_pct"] == 50.0


def test_rank_candidates_sorts_desc():
    cands = [
        {"channel_id": "low", "subscriberCount": 1000, "niche_overlap_pct": 10},
        {"channel_id": "hi",  "subscriberCount": 1000, "niche_overlap_pct": 90,
         "engagement_pct": 5.0, "uploads_last_30d": 10},
    ]
    out = collab_finder.rank_candidates(cands, our_subs=1000)
    assert out[0]["channel_id"] == "hi"
    assert out[0]["fit_score"] >= out[1]["fit_score"]
