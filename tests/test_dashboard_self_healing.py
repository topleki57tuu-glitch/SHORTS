"""
Smoke test for the ``GET /api/self-healing`` dashboard endpoint.

The endpoint touches every self-healing subsystem we added in 2026-05.
The contract we pin here is *resilience*: every section MUST be
present in the response payload, even if its underlying probe has
no data yet (fresh checkout) — operators need a predictable JSON
shape they can graph against.

We don't validate the *values* (those are covered by each subsystem's
own test file) — only that the endpoint stays reachable and the
keys are stable.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    """Build a fresh TestClient against the dashboard FastAPI app."""
    from dashboard.server import app
    return TestClient(app)


def test_self_healing_endpoint_returns_all_sections(client):
    resp = client.get("/api/self-healing")
    assert resp.status_code == 200
    data = resp.json()
    # Every section MUST exist, even if empty / "no data yet".
    for key in ("qa", "heartbeat", "config_diff",
                "regression_guard", "bandits",
                "vlm_calibration", "meta_bandit", "profit_ranker"):
        assert key in data, f"missing section: {key}"


def test_self_healing_qa_shape(client):
    """``qa`` always returns either {recent: [...]} or {error: str}."""
    resp = client.get("/api/self-healing")
    qa = resp.json()["qa"]
    assert "recent" in qa or "error" in qa
    if "recent" in qa:
        assert isinstance(qa["recent"], list)


def test_self_healing_heartbeat_shape(client):
    """``heartbeat`` reports either an error or a structured probe result."""
    resp = client.get("/api/self-healing")
    hb = resp.json()["heartbeat"]
    if "error" in hb:
        return
    # Path is always reported (even if file missing).
    assert "path" in hb
    assert "stale" in hb
    assert "watchdog_kills_60m" in hb
    assert "watchdog_kills_24h" in hb


def test_self_healing_regression_guard_shape(client):
    """``regression_guard`` always returns a verdict shape."""
    resp = client.get("/api/self-healing")
    rg = resp.json()["regression_guard"]
    if "error" in rg:
        return
    assert "ok" in rg
    assert "detail" in rg
    assert "drop_ratio" in rg


def test_self_healing_bandits_includes_registered_modules(client):
    """Every entry in ``bandit_feedback._BANDITS`` must appear in the panel."""
    from core import bandit_feedback as bf
    resp = client.get("/api/self-healing")
    bandits = resp.json()["bandits"]
    if isinstance(bandits, dict) and "error" in bandits:
        pytest.skip(f"bandits section errored: {bandits['error']}")
    expected_labels = {label for _, label in bf._BANDITS}
    assert expected_labels.issubset(set(bandits.keys()))


def test_self_healing_never_500s_on_fresh_checkout(client):
    """Endpoint must survive on a clean install with no journals / logs.

    Pin this so a future refactor doesn't accidentally make the panel
    crash before the operator has anything to observe — that would
    silently break monitoring agents that scrape the endpoint.
    """
    resp = client.get("/api/self-healing")
    assert resp.status_code == 200
    # No section is allowed to be entirely missing.
    assert set(resp.json().keys()) >= {
        "qa", "heartbeat", "config_diff", "regression_guard", "bandits"
    }
