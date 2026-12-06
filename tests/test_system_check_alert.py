"""Tests for the Telegram-alert path in scripts/system_check.py.

The alert is opt-in (``--alert`` / ``--alert-on-warn``) and reuses the
existing ``core.health_alert._send_alert`` plumbing so we don't ship a
second copy of the Telegram-DM logic. These tests verify:

  - No alert is sent when there are no FAIL/WARN items.
  - With ``--alert``, only FAIL items trigger a message; WARN-only
    findings stay silent (matches the operator's intuition: warnings
    should not wake them up).
  - With ``--alert-on-warn``, both FAIL and WARN items trigger.
  - When ``TELEGRAM_OWNER_CHAT_ID`` is empty the function silently
    returns False — no exception, no print spam — matching the pattern
    used by ``cross_post_export`` and ``velocity_launcher``.
  - The composed message is HTML-formatted and contains the host name
    and a per-issue line for each bad item.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


# Load the script as a module via spec so we can call the helpers
# directly without spawning a subprocess (faster, more granular).
_REPO = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "system_check", _REPO / "scripts" / "system_check.py"
)
sc = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(sc)  # type: ignore[union-attr]


@pytest.fixture(autouse=True)
def _clean_results():
    """Each test starts with no findings so they don't pollute each other."""
    sc.results.clear()
    yield
    sc.results.clear()


def test_no_alert_when_all_ok(monkeypatch):
    sc.results.append(("OK", "heartbeat", "fresh"))

    sent = []
    def _fake(text):
        sent.append(text); return True
    monkeypatch.setattr("core.health_alert._send_alert", _fake)

    out = sc._maybe_send_telegram_alert(alert_on_warn=False)
    assert out is False
    assert sent == []


def test_alert_sends_on_fail_only_by_default(monkeypatch):
    sc.results.extend([
        ("OK",   "heartbeat", "fresh"),
        ("WARN", "log_errors", "21 errors in 24h"),
        ("FAIL", "music_sfx_separation", "2 SFX in music dir"),
    ])
    sent = []
    monkeypatch.setattr("core.health_alert._send_alert",
                        lambda t: sent.append(t) or True)

    ok = sc._maybe_send_telegram_alert(alert_on_warn=False)
    assert ok is True
    assert len(sent) == 1
    msg = sent[0]
    # Only the FAIL row must appear.
    assert "music_sfx_separation" in msg
    assert "2 SFX in music dir" in msg
    assert "log_errors" not in msg


def test_alert_on_warn_includes_warnings(monkeypatch):
    sc.results.extend([
        ("WARN", "log_errors", "21 errors"),
        ("FAIL", "music_sfx_separation", "bad files"),
    ])
    sent = []
    monkeypatch.setattr("core.health_alert._send_alert",
                        lambda t: sent.append(t) or True)

    ok = sc._maybe_send_telegram_alert(alert_on_warn=True)
    assert ok is True
    msg = sent[0]
    assert "music_sfx_separation" in msg
    assert "log_errors" in msg


def test_alert_with_only_warn_and_no_warn_flag_is_silent(monkeypatch):
    sc.results.extend([
        ("WARN", "log_errors", "21 errors"),
    ])
    sent = []
    monkeypatch.setattr("core.health_alert._send_alert",
                        lambda t: sent.append(t) or True)

    ok = sc._maybe_send_telegram_alert(alert_on_warn=False)
    assert ok is False
    assert sent == []


def test_alert_silent_when_no_owner_configured(monkeypatch):
    """If TELEGRAM_OWNER_CHAT_ID is empty, _send_alert returns False —
    we must propagate that without raising."""
    sc.results.append(("FAIL", "heartbeat", "stale"))

    # Stub the real _send_alert to mimic "no owner configured".
    monkeypatch.setattr("core.health_alert._send_alert", lambda t: False)

    ok = sc._maybe_send_telegram_alert(alert_on_warn=False)
    assert ok is False


def test_alert_message_uses_html_formatting(monkeypatch):
    """The Telegram bot wrapper sends with parse_mode=HTML, so the
    message body should rely on <b>...</b> not Markdown asterisks."""
    sc.results.append(("FAIL", "disk_usage", "12.5 GB"))
    captured = {}
    def _fake(text):
        captured["text"] = text; return True
    monkeypatch.setattr("core.health_alert._send_alert", _fake)

    sc._maybe_send_telegram_alert(alert_on_warn=False)
    msg = captured["text"]
    assert "<b>" in msg and "</b>" in msg
    assert "system_check" in msg
    # Per-issue line shows the failing check name in bold.
    assert "<b>disk_usage</b>" in msg
    # No leaking Markdown — make sure we didn't accidentally use both.
    assert "**disk_usage**" not in msg
