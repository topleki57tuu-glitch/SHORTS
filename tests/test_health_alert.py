"""Unit tests for core.health_alert."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import health_alert as ha  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(ha, "STATE_PATH", tmp_path / "health_state.yaml")
    yield


def _no_issues(monkeypatch):
    monkeypatch.setattr(ha, "_check_pipeline", lambda now: {"issues": []})
    monkeypatch.setattr(ha, "_check_breakers", lambda: [])
    monkeypatch.setattr(ha, "_check_disk", lambda: (0.0, []))
    monkeypatch.setattr(ha, "_check_log_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_process_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_watchdog_incidents", lambda now: [])
    monkeypatch.setattr(ha, "_check_qg_rejection_rate", lambda: [])
    monkeypatch.setattr(ha, "_check_yt_quota", lambda: [])


def test_check_aggregates_all_probes(monkeypatch):
    monkeypatch.setattr(ha, "_check_pipeline", lambda now: {
        "issues": ["stale_pipeline: ouch"], "failed_24h": 0, "last_render_age_min": 999,
    })
    monkeypatch.setattr(ha, "_check_breakers", lambda: ["breaker_pexels_open: open"])
    monkeypatch.setattr(ha, "_check_disk", lambda: (5500.0, ["disk_full: too big"]))
    monkeypatch.setattr(ha, "_check_log_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_process_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_watchdog_incidents", lambda now: [])
    monkeypatch.setattr(ha, "_check_qg_rejection_rate", lambda: [])
    monkeypatch.setattr(ha, "_check_yt_quota", lambda: [])
    res = ha.check()
    assert len(res["issues"]) == 3
    assert any("stale_pipeline" in x for x in res["issues"])
    assert res["metrics"]["output_mb"] == 5500.0


def test_run_once_no_issues_no_alert(monkeypatch):
    _no_issues(monkeypatch)
    sent = []
    monkeypatch.setattr(ha, "_send_alert", lambda text: sent.append(text) or True)
    res = ha.run_once()
    assert res["alert_sent"] is False
    assert sent == []


def test_run_once_new_issue_triggers_alert(monkeypatch):
    monkeypatch.setattr(ha, "_check_pipeline",
                        lambda now: {"issues": ["stale_pipeline: x"]})
    monkeypatch.setattr(ha, "_check_breakers", lambda: [])
    monkeypatch.setattr(ha, "_check_disk", lambda: (0.0, []))
    monkeypatch.setattr(ha, "_check_log_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_qg_rejection_rate", lambda: [])
    monkeypatch.setattr(ha, "_check_yt_quota", lambda: [])

    sent = []
    monkeypatch.setattr(ha, "_send_alert", lambda text: sent.append(text) or True)
    res = ha.run_once()
    assert res["alert_sent"] is True
    assert "stale_pipeline" in res["new_issues"]
    assert sent and "New issues" in sent[0]


def test_run_once_persistent_issue_does_not_re_alert(monkeypatch):
    monkeypatch.setattr(ha, "_check_pipeline",
                        lambda now: {"issues": ["x: y"]})
    monkeypatch.setattr(ha, "_check_breakers", lambda: [])
    monkeypatch.setattr(ha, "_check_disk", lambda: (0.0, []))
    monkeypatch.setattr(ha, "_check_log_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_qg_rejection_rate", lambda: [])
    monkeypatch.setattr(ha, "_check_yt_quota", lambda: [])
    sent = []
    monkeypatch.setattr(ha, "_send_alert", lambda text: sent.append(text) or True)
    ha.run_once()  # 1st: alerts
    ha.run_once()  # 2nd: same issue, should NOT re-alert
    assert len(sent) == 1


def test_run_once_clear_triggers_resolved_alert(monkeypatch):
    issues = {"current": ["x: y"]}
    monkeypatch.setattr(ha, "_check_pipeline",
                        lambda now: {"issues": list(issues["current"])})
    monkeypatch.setattr(ha, "_check_breakers", lambda: [])
    monkeypatch.setattr(ha, "_check_disk", lambda: (0.0, []))
    monkeypatch.setattr(ha, "_check_log_heartbeat", lambda now: [])
    monkeypatch.setattr(ha, "_check_qg_rejection_rate", lambda: [])
    monkeypatch.setattr(ha, "_check_yt_quota", lambda: [])
    sent = []
    monkeypatch.setattr(ha, "_send_alert", lambda text: sent.append(text) or True)
    ha.run_once()                    # raises
    issues["current"] = []           # clears
    ha.run_once()
    assert len(sent) == 2
    assert "Cleared" in sent[1]


def test_send_alert_no_owner_returns_false(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "TELEGRAM_OWNER_CHAT_ID", "")
    assert ha._send_alert("hi") is False


def test_send_alert_uses_telegram_when_owner_set(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "TELEGRAM_OWNER_CHAT_ID", "12345")

    sent = {}

    def _stub(chat_id, text, parse_mode="HTML"):
        sent["chat_id"] = chat_id
        sent["text"] = text
        return True

    import core.telegram_bot as tb
    monkeypatch.setattr(tb, "_send_message", _stub)
    assert ha._send_alert("hello") is True
    assert sent["chat_id"] == 12345
    assert "hello" in sent["text"]
