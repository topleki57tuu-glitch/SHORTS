"""
Regression tests for the heartbeat + watchdog probes added to
``core.health_alert``.

We patch ``core.heartbeat.heartbeat_path`` and ``settings.PROJECT_ROOT``
to point at tmp paths so tests don't touch real logs.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest


# ─── _check_process_heartbeat ────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc)


def test_heartbeat_missing_flagged(tmp_path):
    from core import health_alert, heartbeat as _hb

    fake = tmp_path / "heartbeat.txt"  # never created
    with patch.object(_hb, "heartbeat_path", return_value=fake):
        issues = health_alert._check_process_heartbeat(_now())
    assert any("heartbeat_missing" in i for i in issues)


def test_heartbeat_fresh_no_issue(tmp_path):
    from core import health_alert, heartbeat as _hb

    fake = tmp_path / "heartbeat.txt"
    fake.write_text("0\n0\n", encoding="utf-8")  # mtime = now
    with patch.object(_hb, "heartbeat_path", return_value=fake):
        issues = health_alert._check_process_heartbeat(_now())
    assert issues == []


def test_heartbeat_stale_flagged(tmp_path):
    from core import health_alert, heartbeat as _hb

    fake = tmp_path / "heartbeat.txt"
    fake.write_text("0\n0\n", encoding="utf-8")
    # Backdate mtime past the threshold.
    old = time.time() - (health_alert.HEARTBEAT_STALE_S + 60)
    import os
    os.utime(fake, (old, old))

    with patch.object(_hb, "heartbeat_path", return_value=fake):
        issues = health_alert._check_process_heartbeat(_now())
    assert any("heartbeat_stale" in i for i in issues)


# ─── _check_watchdog_incidents ───────────────────────────────────────────────

def _write_watchdog_log(p: Path, lines: list[str]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_watchdog_no_log_no_issue(tmp_path, monkeypatch):
    from core import health_alert
    monkeypatch.setattr(health_alert.settings, "PROJECT_ROOT", tmp_path)
    issues = health_alert._check_watchdog_incidents(_now())
    assert issues == []


def test_watchdog_busy_when_24h_count_exceeds(tmp_path, monkeypatch):
    from core import health_alert
    monkeypatch.setattr(health_alert.settings, "PROJECT_ROOT", tmp_path)
    log = tmp_path / "logs" / "watchdog.log"
    now = _now()
    # 4 incidents within last 12 hours, none in last 60min.
    lines = []
    for hours_ago in (3, 6, 8, 11):
        ts = (now - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{ts} | Pipeline UNHEALTHY (PID 123): heartbeat_stale -- killing")
    _write_watchdog_log(log, lines)

    issues = health_alert._check_watchdog_incidents(now)
    assert any("watchdog_busy" in i for i in issues)
    assert not any("watchdog_thrashing" in i for i in issues)


def test_watchdog_thrashing_when_60m_count_exceeds(tmp_path, monkeypatch):
    from core import health_alert
    monkeypatch.setattr(health_alert.settings, "PROJECT_ROOT", tmp_path)
    log = tmp_path / "logs" / "watchdog.log"
    now = _now()
    # 3 incidents within last 30 minutes — clear thrashing.
    lines = []
    for minutes_ago in (5, 15, 25):
        ts = (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{ts} | Pipeline UNHEALTHY (PID 999): memory_cap -- killing")
    _write_watchdog_log(log, lines)

    issues = health_alert._check_watchdog_incidents(now)
    assert any("watchdog_thrashing" in i for i in issues)


def test_watchdog_old_incidents_ignored(tmp_path, monkeypatch):
    from core import health_alert
    monkeypatch.setattr(health_alert.settings, "PROJECT_ROOT", tmp_path)
    log = tmp_path / "logs" / "watchdog.log"
    now = _now()
    # Incidents from 3 days ago — must NOT count toward 24h window.
    lines = []
    for days_ago in (3, 4, 5, 6):
        ts = (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{ts} | Pipeline UNHEALTHY (PID 111): heartbeat_stale -- killing")
    _write_watchdog_log(log, lines)

    issues = health_alert._check_watchdog_incidents(now)
    assert issues == []


def test_watchdog_unrelated_lines_ignored(tmp_path, monkeypatch):
    from core import health_alert
    monkeypatch.setattr(health_alert.settings, "PROJECT_ROOT", tmp_path)
    log = tmp_path / "logs" / "watchdog.log"
    now = _now()
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    # Spawn / Sleeping / Killing-zombies events must NOT count.
    lines = [
        f"{ts} | ==== Watchdog started (PID 1) ====",
        f"{ts} | Spawning: python main.py",
        f"{ts} | Pipeline started (PID 2)",
        f"{ts} | Sleeping 30s before restart...",
        f"{ts} | Killing zombie python.exe PID 5",
    ]
    _write_watchdog_log(log, lines)

    issues = health_alert._check_watchdog_incidents(now)
    assert issues == []
