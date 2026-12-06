"""Tests for core.ops_dashboard rendering."""
import pytest

from core import ops_dashboard


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(ops_dashboard, "OUT_DIR", tmp_path / "dash")
    yield tmp_path


def test_render_md_handles_empty():
    md = ops_dashboard._render_md(
        p={"tasks_total": 0, "tasks_succeeded": 0, "tasks_failed": 0,
           "last_publish_id": None, "last_publish_topic": None},
        perf={"videos_24h": 0, "top3": [], "mean_retention": None},
        money={},
        health={"breakers": {}, "anomalies": [], "sponsor_ready": 0,
                "niche_flags": []},
    )
    assert "Ops Digest" in md
    assert "Publishing" in md
    assert "Performance" in md
    assert "Health" in md


def test_render_md_includes_breakers():
    md = ops_dashboard._render_md(
        p={"tasks_total": 1, "tasks_succeeded": 1, "tasks_failed": 0,
           "last_publish_id": "abc", "last_publish_topic": "AI"},
        perf={"videos_24h": 1, "top3": [
            {"id": "abc", "topic": "AI tools", "views": 1000, "retention": 65.0},
        ], "mean_retention": 65.0},
        money={"spend_24h_usd": 0.42, "spend_7d_usd": 2.10,
               "avg_per_video_usd": 0.05, "per_1k_views_usd": 0.42,
               "top_earners_7d": []},
        health={"breakers": {"pexels": {"open": True}},
                "anomalies": [{"metric": "retention_pct", "today": 30,
                               "baseline_mean": 60, "z_score": -2.5}],
                "sponsor_ready": 2,
                "niche_flags": ["educational"]},
    )
    assert "pexels" in md
    assert "Anomaly" in md
    assert "educational" in md


def test_already_built_initially_false():
    assert ops_dashboard.already_built("2099-01-01") is False


def test_build_creates_file(monkeypatch, tmp_path):
    monkeypatch.setattr(ops_dashboard, "_publishing_section", lambda: {
        "tasks_total": 0, "tasks_succeeded": 0, "tasks_failed": 0,
        "last_publish_id": None, "last_publish_topic": None,
    })
    monkeypatch.setattr(ops_dashboard, "_performance_section", lambda: {
        "videos_24h": 0, "top3": [], "mean_retention": None,
    })
    monkeypatch.setattr(ops_dashboard, "_money_section", lambda: {})
    monkeypatch.setattr(ops_dashboard, "_health_section", lambda: {
        "breakers": {}, "anomalies": [], "sponsor_ready": 0, "niche_flags": [],
    })
    out = ops_dashboard.build(force=True)
    assert out is not None
    assert out.exists()
    assert "Ops Digest" in out.read_text(encoding="utf-8")
