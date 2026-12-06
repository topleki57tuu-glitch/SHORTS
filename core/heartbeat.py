"""
Process liveness heartbeat — `logs/heartbeat.txt` is touched every N seconds
by a daemon thread, so an external watchdog can detect a hung process even
when it's still technically running (deadlocked, network-frozen, GIL-stuck).

Why a file and not a socket?
----------------------------
Lowest possible coupling: a PowerShell watchdog can `(Get-Item).LastWriteTime`
and compare against `now`, no Python interop. Survives venv changes, port
collisions, and partial-state startups. The file is overwritten in place —
no growth, no rotation needed.

What's NOT in here
------------------
We don't track per-task progress here. The pipeline already has step_timer
spans for that. Heartbeat answers exactly one question: "is the main loop
making forward progress?". If not — restart.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from config import settings
from core.logger import logger


_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "logs" / "heartbeat.txt"
_DEFAULT_INTERVAL_S = 30

_thread: threading.Thread | None = None
_lock = threading.Lock()


def heartbeat_path() -> Path:
    """Resolve the heartbeat file path. Override via ``HEARTBEAT_PATH`` env."""
    p = os.environ.get("HEARTBEAT_PATH") or str(
        getattr(settings, "HEARTBEAT_PATH", _DEFAULT_PATH)
    )
    return Path(p)


def touch(path: Path | None = None) -> None:
    """Write ``<unix_ts>\\n<pid>`` to the heartbeat file. Atomic enough for
    LastWriteTime-based readers (the OS updates mtime on close)."""
    p = path or heartbeat_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = f"{int(time.time())}\n{os.getpid()}\n"
    try:
        p.write_text(payload, encoding="utf-8")
    except Exception as e:
        # Heartbeat must NEVER raise upward — it's an observability hook,
        # not a critical path. Log at debug to avoid spamming if disk is full.
        logger.debug(f"heartbeat: write failed ({e})")


def _loop(interval_s: float) -> None:
    while True:
        touch()
        time.sleep(interval_s)


def start_background(interval_s: float | None = None) -> bool:
    """Spin a daemon thread that touches the heartbeat file periodically.

    Idempotent — second call is a no-op. Returns True if started in this
    call, False if already running.
    """
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return False
        ival = float(interval_s if interval_s is not None
                     else getattr(settings, "HEARTBEAT_INTERVAL_S", _DEFAULT_INTERVAL_S))
        # Touch once synchronously so the file exists immediately — readers
        # checking right after process start don't get a false "missing" hit.
        touch()
        _thread = threading.Thread(
            target=_loop, args=(ival,),
            daemon=True, name="heartbeat",
        )
        _thread.start()
        logger.info(f"heartbeat: writing {heartbeat_path()} every {ival:.0f}s")
        return True


def is_stale(max_age_s: float, path: Path | None = None) -> bool:
    """True if the heartbeat file is missing or older than ``max_age_s``.

    Used in tests; the production check lives in ``scripts/watchdog.ps1``
    in PowerShell to avoid a Python dependency for the watchdog itself.
    """
    p = path or heartbeat_path()
    if not p.exists():
        return True
    try:
        mtime = p.stat().st_mtime
    except Exception:
        return True
    return (time.time() - mtime) > float(max_age_s)
