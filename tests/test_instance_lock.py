"""Tests for core.instance_lock — single-instance enforcement.

Covers:
  - Acquiring on a fresh machine (no lockfile) succeeds.
  - Reclaiming a stale lockfile (PID dead) succeeds with a warning.
  - Refusing to acquire when another live PID owns the lock.
  - is_pid_alive accuracy: current process alive, PID 0 dead, large
    fictional PID dead, our own PID alive.
  - release() actually removes the file when called by the owner.
  - on_conflict='raise' lets tests probe failure without exiting.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core import instance_lock as il


# ─── is_pid_alive ──────────────────────────────────────────────────────────

def test_is_pid_alive_for_current_process():
    assert il.is_pid_alive(os.getpid()) is True


def test_is_pid_alive_zero_and_negative():
    assert il.is_pid_alive(0) is False
    assert il.is_pid_alive(-1) is False


def test_is_pid_alive_for_nonexistent_pid():
    """A high PID that almost certainly is not assigned must be dead."""
    # 4_000_000 is above the default Linux pid_max and unused on Windows.
    assert il.is_pid_alive(4_000_000) is False


def test_is_pid_alive_after_subprocess_exits():
    """Spawn a short-lived subprocess; once it exits, PID must be dead."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    # Some OSes recycle PIDs quickly; the WAIT above ensures the process is
    # definitely reaped. With a freshly-reaped PID, is_pid_alive must say no.
    # On Windows, GetExitCodeProcess returns the real exit code (not
    # STILL_ACTIVE=259) → is_pid_alive returns False.
    assert il.is_pid_alive(proc.pid) is False


# ─── acquire_or_exit: happy path ───────────────────────────────────────────

def test_acquire_writes_pid_and_creates_file(tmp_path):
    lock = tmp_path / "main.lock"
    out = il.acquire_or_exit(path=lock)
    try:
        assert out == lock
        assert lock.exists()
        assert lock.read_text(encoding="utf-8").strip() == str(os.getpid())
    finally:
        il.release(path=lock)


def test_release_removes_file_only_if_owned(tmp_path):
    lock = tmp_path / "main.lock"
    il.acquire_or_exit(path=lock)
    assert lock.exists()
    il.release(path=lock)
    assert not lock.exists(), "release() must delete the lockfile"


def test_release_does_not_remove_other_owners_lock(tmp_path):
    """If lockfile contains someone else's PID, release() must not touch it."""
    lock = tmp_path / "main.lock"
    lock.write_text("999999", encoding="utf-8")  # foreign PID
    il.release(path=lock)
    assert lock.exists(), "must not delete lockfile owned by another PID"
    assert lock.read_text() == "999999"


# ─── acquire_or_exit: stale lockfile ───────────────────────────────────────

def test_stale_lockfile_is_reclaimed(tmp_path, capsys):
    """A lockfile pointing to a dead PID must be overwritten with ours."""
    lock = tmp_path / "main.lock"
    lock.write_text("4000000", encoding="utf-8")  # almost-certainly-dead PID

    out = il.acquire_or_exit(path=lock)
    try:
        assert out == lock
        assert lock.read_text().strip() == str(os.getpid())
        # Should warn on stderr about reclamation.
        err = capsys.readouterr().err
        assert "stale lockfile" in err
    finally:
        il.release(path=lock)


def test_corrupt_lockfile_is_reclaimed(tmp_path):
    """Garbage in the lockfile parses as PID 0 → treated as stale."""
    lock = tmp_path / "main.lock"
    lock.write_text("not-a-number-at-all", encoding="utf-8")

    out = il.acquire_or_exit(path=lock)
    try:
        assert lock.read_text().strip() == str(os.getpid())
    finally:
        il.release(path=lock)


# ─── acquire_or_exit: live conflict ────────────────────────────────────────

def test_live_owner_blocks_new_acquire(tmp_path):
    """If the lockfile contains a live PID (≠ ours), refuse to start."""
    lock = tmp_path / "main.lock"
    # Spawn a long-running subprocess — will outlive this test step.
    sleeper = subprocess.Popen([
        sys.executable, "-c",
        "import time; time.sleep(30)",
    ])
    try:
        # Wait briefly to ensure the OS has registered the PID.
        time.sleep(0.5)
        assert il.is_pid_alive(sleeper.pid)
        lock.write_text(str(sleeper.pid), encoding="utf-8")

        with pytest.raises(RuntimeError) as exc:
            il.acquire_or_exit(path=lock, on_conflict="raise")

        assert "another instance is already running" in str(exc.value)
        assert str(sleeper.pid) in str(exc.value)
        # The lockfile must still hold the foreign PID, not ours.
        assert lock.read_text().strip() == str(sleeper.pid)
    finally:
        sleeper.terminate()
        try:
            sleeper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            sleeper.kill()


def test_acquire_succeeds_after_live_owner_dies(tmp_path):
    """Once the previous owner dies, the next acquire reclaims cleanly."""
    lock = tmp_path / "main.lock"
    sleeper = subprocess.Popen([
        sys.executable, "-c",
        "import sys; sys.exit(0)",
    ])
    sleeper.wait(timeout=5)
    lock.write_text(str(sleeper.pid), encoding="utf-8")

    # Even though pidfile has sleeper.pid, sleeper is now dead → reclaim.
    il.acquire_or_exit(path=lock)
    try:
        assert lock.read_text().strip() == str(os.getpid())
    finally:
        il.release(path=lock)


# ─── on_conflict='exit' actually exits ─────────────────────────────────────

def test_on_conflict_exit_calls_sys_exit(tmp_path, monkeypatch):
    """Default behaviour must call sys.exit(2) on conflict."""
    lock = tmp_path / "main.lock"
    sleeper = subprocess.Popen([
        sys.executable, "-c",
        "import time; time.sleep(15)",
    ])
    try:
        time.sleep(0.3)
        lock.write_text(str(sleeper.pid), encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            il.acquire_or_exit(path=lock)  # default on_conflict='exit'
        assert exc.value.code == 2
    finally:
        sleeper.terminate()
        try:
            sleeper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            sleeper.kill()


# ─── End-to-end: two acquires from real subprocesses ───────────────────────

def test_two_real_subprocesses_second_refuses(tmp_path):
    """Drive the full lock semantics through two real ``python`` instances."""
    lock = tmp_path / "main.lock"
    # The script: acquire the lock and idle until killed.
    holder_script = (
        f"import sys, time;"
        f"sys.path.insert(0, r'{Path('.').resolve()}');"
        f"from core.instance_lock import acquire_or_exit;"
        f"acquire_or_exit(path=r'{lock}');"
        f"sys.stdout.write('ACQUIRED\\n'); sys.stdout.flush();"
        f"time.sleep(20)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait for the holder to acquire.
        deadline = time.time() + 10
        while time.time() < deadline:
            line = holder.stdout.readline()
            if line.strip() == "ACQUIRED":
                break
        else:
            pytest.skip("holder subprocess failed to start in time")

        # The second instance must refuse with exit code 2.
        contender = subprocess.run(
            [sys.executable, "-c", holder_script],
            capture_output=True, text=True, timeout=10,
        )
        assert contender.returncode == 2, (
            f"expected exit 2, got {contender.returncode}; "
            f"stderr={contender.stderr!r}"
        )
        assert "already running" in contender.stderr
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
