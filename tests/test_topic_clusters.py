"""Tests for core.topic_clusters greedy clustering."""
import pytest

from core import topic_clusters


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(topic_clusters, "LOG_PATH", tmp_path / "tc.yaml")
    yield


def test_label_for_picks_common_words():
    from core.text_vec import vectorise, centroid
    topics = ["Python AI tutorial", "Python AI guide", "Python AI tricks"]
    cent = centroid(vectorise(t) for t in topics)
    label = topic_clusters._label_for(cent, topics, k=2)
    assert "python" in label.lower()


def test_cluster_groups_similar(monkeypatch):
    monkeypatch.setattr(topic_clusters, "_fetch_topics", lambda limit: [
        (1, "Python AI agent tutorial"),
        (2, "Python AI agent guide"),
        (3, "Python AI agent walkthrough"),
        (4, "Vegan pasta recipe carbonara"),
        (5, "Vegan pasta carbonara guide"),
    ])
    out = topic_clusters.cluster()
    assert len(out) >= 2
    # Sizes >= 2 (min_cluster_size).
    assert all(c["size"] >= 2 for c in out)
    # The biggest cluster is python-AI (3 members).
    assert out[0]["size"] == 3


def test_cluster_drops_singletons(monkeypatch):
    monkeypatch.setattr(topic_clusters, "_fetch_topics", lambda limit: [
        (1, "Truly unique alpha topic"),
        (2, "Completely different beta subject"),
    ])
    out = topic_clusters.cluster()
    assert out == []


def test_load_returns_persisted(monkeypatch):
    monkeypatch.setattr(topic_clusters, "_fetch_topics", lambda limit: [
        (1, "AI agents in Python"),
        (2, "AI agents Python tutorial"),
    ])
    topic_clusters.cluster()
    loaded = topic_clusters.load()
    assert loaded
    assert loaded[0]["size"] == 2
