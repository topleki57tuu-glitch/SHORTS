"""Single-instance enforcement via PID-file.

Why this exists
---------------
The watchdog at ``scripts/watchdog.ps1`` launches ``main.py`` once. Nothing
prevents a second copy from being started in parallel (e.g. user double-
clicks ``main.py`` from Explorer, which runs ``py.exe`` via Windows file
association). Two instances cause:

  - Telegram ``409 Conflict on getUpdates`` — both bots fight for the
    same long-poll connection.
  - Database write contention and races on the publish-queue.
  - Double rendering / double posting once API quota recovers.

Strategy
--------
On startup we acquire ``logs/main.lock``:
  1. If the file exists AND the PID inside is alive → exit(2) with a
     clear message; the new instance refuses to start.
  2. If the file exists but the PID is dead (crash, kill -9, OS reboot)
     → overwrite with our PID and proceed.
  3. If no file → write our PID.

The file is removed via ``atexit`` on clean shutdown. Hard kills leave a
stale lockfile, which is automatically reclaimed on the next start
because the dead PID won't pass the liveness check.

Usage
-----
Call ``acquire_or_exit()`` exactly once, as early as possible in
``main.py`` (after env loading, before heavy imports).
"""
from __future__ import annotations

import atexit
import os
import sys
from pathlib import Path

# Default lock-file path. Tests can override via ``acquire_or_exit(path=...)``.
DEFAULT_LOCK_PATH = Path("logs") / "main.lock"


# ─── Cross-platform liveness check ──────────────────────────────────────────

def is_pid_alive(pid: int) -> bool:
    """Return True iff a process with this PID currently exists.

    Pure stdlib — no psutil dependency. Returns False for pid <= 0.
    """
    if pid <= 0:
        return False

    if sys.platform == "win32":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            h = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not h:
                # ERROR_INVALID_PARAMETER (87) → no such PID → dead.
                # Other errors (5: access denied) → process exists but
                # we can't query — treat as alive to be safe.
                err = ctypes.windll.kernel32.GetLastError()
                return err == 5  # access-denied implies alive
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(
                    h, ctypes.byref(code)
                ):
                    return True
                return code.value == STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            # Any failure → assume alive (safer than racing).
            return True

    # POSIX: kill(pid, 0) probes existence without actually signalling.
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but we can't signal it (different user).
        return True
    except OSError:
        return False


# ─── Public API ─────────────────────────────────────────────────────────────

def acquire_or_exit(
    *,
    path: Path | None = None,
    on_conflict: str = "exit",
) -> Path:
    """Acquire the singleton lock or refuse to start.

    Args:
        path:        custom lock-file path (default ``logs/main.lock``).
        on_conflict: ``"exit"`` (default) calls ``sys.exit(2)``;
                     ``"raise"`` raises ``RuntimeError`` (used by tests).

    Returns:
        The lock-file path that was actually acquired.
    """
    lock_path = Path(path) if path is not None else DEFAULT_LOCK_PATH
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    if lock_path.exists():
        existing = _read_pid(lock_path)
        if existing > 0 and existing != os.getpid() and is_pid_alive(existing):
            msg = (
                f"main.py: another instance is already running "
                f"(PID {existing}). Refusing to start.\n"
                f"  lockfile: {lock_path.resolve()}\n"
                f"  fix: stop the other process, or remove the lockfile "
                f"if you are sure it is stale.\n"
            )
            if on_conflict == "raise":
                raise RuntimeError(msg.strip())
            sys.stderr.write(msg)
            sys.exit(2)
        # Stale lock — log and reclaim.
        sys.stderr.write(
            f"main.py: reclaiming stale lockfile "
            f"(previous PID {existing} no longer alive)\n"
        )

    lock_path.write_text(str(os.getpid()), encoding="utf-8")

    # Register cleanup. Re-entry on second call is harmless: atexit dedupes
    # via function identity, but we register a fresh closure each time so
    # tests can invoke acquire_or_exit() multiple times with different paths.
    atexit.register(_release, lock_path, os.getpid())
    return lock_path


def release(path: Path | None = None) -> None:
    """Manually release the lock (normally handled by ``atexit``)."""
    lock_path = Path(path) if path is not None else DEFAULT_LOCK_PATH
    _release(lock_path, os.getpid())


# ─── Internals ──────────────────────────────────────────────────────────────

def _read_pid(lock_path: Path) -> int:
    try:
        return int(lock_path.read_text(encoding="utf-8").strip() or "0")
    except (ValueError, OSError):
        return 0


def _release(lock_path: Path, expected_pid: int) -> None:
    """Delete the lock-file iff it still belongs to us."""
    try:
        if not lock_path.exists():
            return
        if _read_pid(lock_path) == expected_pid:
            try:
                lock_path.unlink()
            except OSError:
                pass
    except Exception:
        # Never let cleanup raise during shutdown.
        pass
