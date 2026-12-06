"""Tests for core.content_gap intersection."""
import pytest

from core import content_gap


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(content_gap, "LOG_PATH", tmp_path / "g.yaml")
    yield


def test_find_with_no_signals_returns_empty(monkeypatch):
    monkeypatch.setattr(content_gap, "_niche_keywords", lambda: [])
    monkeypatch.setattr(content_gap, "_existing_centroids", lambda: [])
    monkeypatch.setattr(content_gap, "_trending_topics", lambda: [])
    monkeypatch.setattr(content_gap, "_audience_questions", lambda: [])
    out = content_gap.find()
    assert out == []


def test_find_surfaces_uncovered_trend(monkeypatch):
    monkeypatch.setattr(content_gap, "_niche_keywords", lambda: ["AI"])
    monkeypatch.setattr(content_gap, "_existing_centroids", lambda: [])
    monkeypatch.setattr(content_gap, "_trending_topics", lambda: [
        {"topic": "Brand new AI tool dropped", "momentum": 0.8, "band": "rising"},
    ])
    monkeypatch.setattr(content_gap, "_audience_questions", lambda: [])
    out = content_gap.find()
    assert out
    assert out[0]["source"] == "trend"
    assert out[0]["kw_match"] is True


def test_find_filters_overlapping(monkeypatch):
    from core.text_vec import vectorise
    monkeypatch.setattr(content_gap, "_niche_keywords", lambda: [])
    monkeypatch.setattr(content_gap, "_existing_centroids", lambda: [
        {"label": "AI tools", "centroid": vectorise("New AI tool released today")},
    ])
    monkeypatch.setattr(content_gap, "_trending_topics", lambda: [
        {"topic": "New AI tool released today", "momentum": 0.9, "band": "rising"},
    ])
    monkeypatch.setattr(content_gap, "_audience_questions", lambda: [])
    out = content_gap.find()
    # Should be filtered as too similar to existing cluster.
    assert all(g.get("source") != "trend" or g["overlap"] <= 0.35 for g in out)


def test_find_includes_viewer_questions(monkeypatch):
    monkeypatch.setattr(content_gap, "_niche_keywords", lambda: [])
    monkeypatch.setattr(content_gap, "_existing_centroids", lambda: [])
    monkeypatch.setattr(content_gap, "_trending_topics", lambda: [])
    monkeypatch.setattr(content_gap, "_audience_questions", lambda: [
        "How to use embeddings effectively?",
    ])
    out = content_gap.find()
    sources = [g["source"] for g in out]
    assert "viewer_question" in sources


def test_find_persists_snapshot(monkeypatch):
    monkeypatch.setattr(content_gap, "_niche_keywords", lambda: ["AI"])
    monkeypatch.setattr(content_gap, "_existing_centroids", lambda: [])
    monkeypatch.setattr(content_gap, "_trending_topics", lambda: [
        {"topic": "fresh AI angle", "momentum": 0.5, "band": "rising"},
    ])
    monkeypatch.setattr(content_gap, "_audience_questions", lambda: [])
    content_gap.find()
    loaded = content_gap.load()
    assert loaded
