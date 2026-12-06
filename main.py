#!/usr/bin/env python3
"""
AI Shorts Factory - Main Entry Point
Modular pipeline for automated content creation

Usage:
    python main.py                    # primary workspace, reads .env
    python main.py --config .env.en   # second workspace (e.g. English fork)
"""

import argparse
import asyncio
import os
import sys
import threading


def _enable_fault_diagnostics() -> None:
    """Capture stack traces on hard crashes AND every minute regardless.

    Mystery: every ~6 minutes the python.exe process exits with no exit
    code, no "Pipeline UNHEALTHY" entry from the watchdog, and no
    Windows Application Error event. That eliminates SIGSEGV, watchdog
    kill, and clean ``return`` from main(). Two suspects remain:
    silent exception ladder back through ``asyncio.run`` returning, or
    an external ``TerminateProcess`` we haven't traced. ``faulthandler``
    snapshots all-thread stacks every 60s to ``logs/faulthandler.log``
    so the snapshot captured ~5 min after start tells us exactly what
    was running just before death. Cheap (one read of /proc-equivalent
    every 60s) and survives crashes by virtue of being a low-level
    facility.
    """
    try:
        import faulthandler
        import time
        from pathlib import Path

        log = Path("logs") / "faulthandler.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        # Append-binary so writes from the C-level handler can't tangle
        # with Python text-mode buffering.
        fp = open(log, "ab", buffering=0)
        fp.write(
            f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"pid={os.getpid()} new run ===\n".encode()
        )
        faulthandler.enable(file=fp, all_threads=True)

        def _periodic_dump() -> None:
            t0 = time.time()
            while True:
                time.sleep(60)
                elapsed = int(time.time() - t0)
                try:
                    fp.write(
                        f"\n--- t+{elapsed}s "
                        f"{time.strftime('%H:%M:%S')} all-threads stack dump ---\n".encode()
                    )
                    faulthandler.dump_traceback(file=fp, all_threads=True)
                    fp.write(b"\n")
                except Exception as e:
                    try:
                        fp.write(f"dump_traceback failed: {e}\n".encode())
                    except Exception:
                        pass

        t = threading.Thread(target=_periodic_dump, daemon=True,
                             name="faultdump")
        t.start()
    except Exception as e:
        sys.stderr.write(f"faulthandler setup failed: {e}\n")


# Engage diagnostics BEFORE any heavy imports — we want the periodic
# dump thread alive even if a downstream import hangs.
_enable_fault_diagnostics()


def _early_load_env() -> None:
    """Load `.env`-style file BEFORE importing config so pydantic-settings
    sees the right values. Only acts when `--config FILE` is passed; the
    default behaviour (reading the canonical `.env`) is preserved.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--config", default=None,
                        help="Path to alternate .env file (default: .env)")
    # parse_known_args so any extra flags pass through unchanged.
    args, _ = parser.parse_known_args()
    if not args.config:
        return
    path = args.config
    if not os.path.exists(path):
        sys.stderr.write(f"--config: file not found: {path}\n")
        sys.exit(2)
    try:
        from dotenv import load_dotenv  # part of pydantic-settings deps
        load_dotenv(path, override=True)
        # Tell pydantic-settings to use this file as well, in case any keys
        # were not set as environment variables but only in the file.
        os.environ["ENV_FILE"] = path
        sys.stderr.write(f"main: loaded config from {path}\n")
    except Exception as e:
        sys.stderr.write(f"main: failed to load {path}: {e}\n")
        sys.exit(2)


_early_load_env()


def _early_apply_rollback() -> None:
    """If ``regression_guard`` left a ``.env.rollback`` from the previous
    run, merge it into ``.env`` BEFORE pydantic-settings reads the file.

    This closes the last "human-in-the-loop" gap: when the guard detects
    a 35%+ retention drop, it writes ``.env.rollback`` with the previous
    cohort's values; the watchdog restarts pipeline within a few minutes;
    on the next start we merge those values in and the bad config is
    automatically reverted with no operator action.
    """
    try:
        # Import lazily — failures here must not block startup, only log.
        from core.regression_guard import consume_rollback_at_startup
        result = consume_rollback_at_startup()
        if result.get("applied"):
            sys.stderr.write(
                f"main: auto-applied rollback for "
                f"{len(result['applied'])} key(s): "
                f"{result['applied']}\n"
            )
    except Exception as e:
        sys.stderr.write(f"main: rollback auto-apply skipped ({e})\n")


_early_apply_rollback()


def _acquire_singleton_lock() -> None:
    """Refuse to start if another ``main.py`` is already running.

    Without this, double-launching (e.g. user double-clicks ``main.py`` from
    Explorer while the watchdog has already started one) causes Telegram
    409 conflicts, double DB writes, and double-publishing once API quota
    recovers. ``--no-lock`` bypasses for ad-hoc / debug runs.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--no-lock", action="store_true",
                        help="Skip the single-instance lock check")
    args, _ = parser.parse_known_args()
    if args.no_lock or os.getenv("MAIN_NO_LOCK") == "1":
        return
    try:
        from core.instance_lock import acquire_or_exit
        acquire_or_exit()
    except SystemExit:
        raise
    except Exception as e:
        # Lock infra failure should not block startup — log and continue.
        sys.stderr.write(f"main: instance_lock unavailable ({e}); continuing\n")


# NOTE: _acquire_singleton_lock() is intentionally NOT called at import
# time — that would refuse to start a test runner that does ``import main``
# while the production process is alive. The lock is acquired below from
# the ``if __name__ == "__main__"`` guard, which is the only path that
# actually runs the pipeline.


# Windows: suppress the "python.exe — application error" modal that pops up on
# access violations / heap corruption (a recurring Python 3.14 issue with
# heavy native deps like moviepy/PIL/numpy). Without this, a crash leaves a
# zombie process waiting for a click on OK — and the watchdog can't restart
# until somebody dismisses it. SetErrorMode flags:
#   0x0001 SEM_FAILCRITICALERRORS — no "drive not ready" dialogs
#   0x0002 SEM_NOGPFAULTERRORBOX   — no Dr. Watson dialog on access violation
#   0x8000 SEM_NOOPENFILEERRORBOX  — no missing-file dialogs
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        # Also disable the WER (Windows Error Reporting) UI for this process.
        try:
            ctypes.windll.kernel32.SetThreadErrorMode(0x0001 | 0x0002, None)
        except Exception:
            pass
    except Exception:
        pass

from core.pipeline import Pipeline
from core.logger import setup_logger
from config import settings

logger = setup_logger(__name__)


def _find_free_port(preferred: int, *, host: str = "127.0.0.1", attempts: int = 10) -> int | None:
    """Return a port we can actually bind, starting from ``preferred``.

    Walks ``preferred..preferred+attempts-1`` and returns the first one
    that ``bind`` accepts. Without this, a zombie ``python.exe`` from a
    previous run holding 8765 would print a confusing ``[Errno 10048]``
    from uvicorn at startup and the dashboard would silently die — the
    pipeline still ran but you'd lose visibility.
    """
    import socket

    for i in range(max(1, attempts)):
        candidate = preferred + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, candidate))
            except OSError:
                continue
        return candidate
    return None


def _run_dashboard():
    """Run the dashboard in a background thread alongside the pipeline."""
    try:
        import uvicorn
        preferred = int(getattr(settings, "DASHBOARD_PORT", 8765))
        port = _find_free_port(preferred)
        if port is None:
            logger.warning(
                f"Dashboard: ports {preferred}..{preferred + 9} are all busy "
                f"(likely a zombie python.exe from a previous run). "
                f"Skipping dashboard — pipeline continues normally."
            )
            return
        if port != preferred:
            logger.warning(
                f"Dashboard: preferred port {preferred} busy; using {port} instead"
            )
        logger.info(f"Dashboard: starting on http://127.0.0.1:{port} "
                    f"(workspace={getattr(settings, 'WORKSPACE_NAME', 'default')})")
        uvicorn.run(
            "dashboard.server:app",
            host="127.0.0.1",
            port=port,
            log_level="warning",  # keep console clean; loguru handles pipeline logs
            access_log=False,
        )
    except Exception as e:
        logger.error(f"Dashboard failed: {e}")


async def main():
    """Main entry point for the AI Shorts Factory"""
    logger.info("Starting AI Shorts Factory")

    # Liveness heartbeat — `logs/heartbeat.txt` mtime is the watchdog's
    # signal that the main process is still making progress. Started
    # FIRST so a slow-starting dashboard / telegram bot can't delay it.
    try:
        from core.heartbeat import start_background as _hb_start
        _hb_start()
    except Exception as e:
        logger.warning(f"heartbeat start failed: {e}")

    # Spin dashboard in a daemon thread unless explicitly disabled.
    if os.getenv("DASHBOARD_ENABLED", "true").lower() in ("1", "true", "yes"):
        threading.Thread(target=_run_dashboard, daemon=True, name="dashboard").start()

    # Telegram DM bot — long-polls for /start commands and replies with the
    # lead magnet. Quietly no-ops when TELEGRAM_BOT_TOKEN is missing.
    try:
        from core.telegram_bot import start_background as _tg_start
        _tg_start()
    except Exception as e:
        logger.warning(f"telegram_bot start failed: {e}")

    pipeline = Pipeline()

    try:
        await pipeline.run()
    except KeyboardInterrupt:
        logger.info("Received interrupt signal, shutting down...")
    except Exception as e:
        logger.opt(exception=True).error(f"Pipeline failed: {e}")
        raise
    finally:
        logger.info("AI Shorts Factory stopped")


def _run_supervised():
    """Top-level supervisor: if main() crashes (network blip, OS wake glitch),
    log and restart with backoff. Only KeyboardInterrupt exits cleanly.
    """
    import time
    backoff = 5
    while True:
        try:
            asyncio.run(main())
            return  # clean exit
        except KeyboardInterrupt:
            logger.info("Supervisor: KeyboardInterrupt — exiting")
            return
        except Exception as e:
            logger.error(f"Supervisor: pipeline crashed ({type(e).__name__}: {e}); "
                         f"restarting in {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    # Acquire the single-instance lock here (not at module top-level) so
    # that ``import main`` from test runners does not trip it when the
    # production process is alive.
    _acquire_singleton_lock()
    _run_supervised()
