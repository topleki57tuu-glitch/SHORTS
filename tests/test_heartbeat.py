"""Tests for the liveness heartbeat module."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest


@pytest.fixture()
def hb_path(tmp_path, monkeypatch):
    """Point heartbeat at a temp file so tests don't touch real logs/."""
    p = tmp_path / "heartbeat.txt"
    monkeypatch.setenv("HEARTBEAT_PATH", str(p))
    yield p


def test_touch_writes_pid_and_unix_ts(hb_path):
    """One synchronous touch must produce a file with epoch + pid lines."""
    from core.heartbeat import touch
    touch()
    assert hb_path.exists()
    lines = hb_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 2
    ts = int(lines[0])
    assert abs(ts - int(time.time())) < 5  # within 5 seconds
    pid = int(lines[1])
    assert pid == os.getpid()


def test_touch_creates_parent_dir(tmp_path, monkeypatch):
    """If the heartbeat dir doesn't exist yet, touch must create it."""
    nested = tmp_path / "nested" / "subdir" / "hb.txt"
    monkeypatch.setenv("HEARTBEAT_PATH", str(nested))
    from core.heartbeat import touch
    touch()
    assert nested.exists()


def test_is_stale_for_missing_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HEARTBEAT_PATH", str(tmp_path / "nope.txt"))
    from core.heartbeat import is_stale
    assert is_stale(max_age_s=10) is True


def test_is_stale_returns_false_for_fresh_file(hb_path):
    from core.heartbeat import touch, is_stale
    touch()
    assert is_stale(max_age_s=60) is False


def test_is_stale_returns_true_for_old_file(hb_path):
    """Backdate the file's mtime and confirm staleness detection."""
    from core.heartbeat import touch, is_stale
    touch()
    old = time.time() - 300  # 5 minutes ago
    os.utime(hb_path, (old, old))
    assert is_stale(max_age_s=120) is True


def test_start_background_is_idempotent(hb_path, monkeypatch):
    """Second call must NOT spawn a second daemon thread."""
    # Reset module-level state — pytest may import core.heartbeat before
    # our fixture moves the path.
    import core.heartbeat as hb
    hb._thread = None

    started_first = hb.start_background(interval_s=60)
    started_second = hb.start_background(interval_s=60)
    assert started_first is True
    assert started_second is False


def test_touch_swallows_disk_errors(monkeypatch, tmp_path):
    """If write_text raises (full disk, permission), touch must NOT propagate."""
    bad = tmp_path / "hb.txt"
    monkeypatch.setenv("HEARTBEAT_PATH", str(bad))

    import core.heartbeat as hb

    def _boom(self, *a, **k):  # noqa: ARG001
        raise PermissionError("simulated full disk")

    monkeypatch.setattr(Path, "write_text", _boom)
    # Must not raise.
    hb.touch()
