"""
Network resilience helpers: retry with backoff for transient errors, plus a
wake-up detector that pauses heavy work until the OS network is healthy again.

Why: Windows laptops frequently encounter `[SSL: WRONG_VERSION_NUMBER]`,
ConnectionResetError, socket.gaierror, ssl.SSLEOFError after wake-from-sleep
or Wi-Fi reconnects. These are transient and a short retry typically fixes them.
"""

from __future__ import annotations

import socket
import ssl
import time
from typing import Callable, TypeVar

import requests

from core.logger import logger


T = TypeVar("T")

# Errors we retry on (transient network/TLS failures).
TRANSIENT_EXCEPTIONS: tuple[type[BaseException], ...] = (
    ssl.SSLError,
    ssl.SSLEOFError,
    ConnectionError,           # base for ConnectionReset, ConnectionAborted, etc.
    socket.gaierror,
    socket.timeout,
    TimeoutError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.SSLError,
    requests.exceptions.ChunkedEncodingError,
)


def _is_transient(exc: BaseException) -> bool:
    """Heuristic: is this error worth retrying?"""
    if isinstance(exc, TRANSIENT_EXCEPTIONS):
        return True
    msg = str(exc).lower()
    # googleapiclient wraps low-level SSL failures inside HttpError sometimes.
    transient_substrings = (
        "wrong_version_number",
        "ssl",
        "eof",
        "connection reset",
        "connection aborted",
        "broken pipe",
        "max retries exceeded",
        "temporary failure in name resolution",
        "read operation timed out",
        "the read operation timed out",
        "remotedisconnected",
        "[winerror 10013]",  # socket access denied / permission denied
        "[winerror 10054]",  # connection forcibly closed
        "[winerror 10060]",  # connection timed out
        "[winerror 10061]",  # actively refused
    )
    return any(s in msg for s in transient_substrings)


def with_retry(
    func: Callable[..., T],
    *args,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    label: str = "",
    **kwargs,
) -> T:
    """
    Run `func(*args, **kwargs)` with exponential-backoff retry on transient errors.

    Delays: 2s, 4s, 8s, 16s (capped at max_delay). Non-transient errors raise immediately.
    """
    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            last_exc = e
            if not _is_transient(e):
                raise
            if attempt == max_attempts:
                logger.warning(
                    f"net_resilience: {label or func.__name__} failed after "
                    f"{attempt} attempts ({type(e).__name__}: {e})"
                )
                raise
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            logger.info(
                f"net_resilience: {label or func.__name__} transient error "
                f"({type(e).__name__}); retry {attempt}/{max_attempts - 1} in {delay:.0f}s"
            )
            time.sleep(delay)
    # Should be unreachable, but keep type checker happy.
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("with_retry: no attempts executed")


async def with_retry_async(
    func: Callable[..., Any],
    *args,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    label: str = "",
    **kwargs,
) -> Any:
    """
    Run async `func(*args, **kwargs)` with exponential-backoff retry on transient errors.

    Delays: 2s, 4s, 8s, 16s (capped at max_delay). Non-transient errors raise immediately.
    """
    import asyncio
    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            last_exc = e
            if not _is_transient(e):
                raise
            if attempt == max_attempts:
                logger.warning(
                    f"net_resilience_async: {label or func.__name__} failed after "
                    f"{attempt} attempts ({type(e).__name__}: {e})"
                )
                raise
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            logger.info(
                f"net_resilience_async: {label or (getattr(func, '__name__', None) or str(func))} transient error "
                f"({type(e).__name__}); retry {attempt}/{max_attempts - 1} in {delay:.0f}s"
            )
            await asyncio.sleep(delay)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("with_retry_async: no attempts executed")


# ---- Wake-up detection ----------------------------------------------------

_LAST_HEARTBEAT = time.monotonic()
_WAKE_GRACE_SECONDS = 20.0  # if monotonic gap > this, treat as "we just woke up"


def heartbeat() -> None:
    """Call periodically (e.g., per scheduler tick) to update the wake detector."""
    global _LAST_HEARTBEAT
    _LAST_HEARTBEAT = time.monotonic()


def detect_wake() -> float:
    """
    Return seconds since last heartbeat if it looks like we just woke from sleep
    (i.e., a large unexpected gap), else 0.

    Heuristic: if the wall clock jumps forward by much more than the scheduler
    interval should allow, we likely missed time due to OS sleep.
    """
    gap = time.monotonic() - _LAST_HEARTBEAT
    if gap > _WAKE_GRACE_SECONDS * 6:  # ~2 minutes
        return gap
    return 0.0


def wait_for_network(timeout: float = 60.0, probe_url: str = "https://www.google.com") -> bool:
    """Block until a probe URL is reachable, or `timeout` seconds elapse."""
    deadline = time.monotonic() + timeout
    delay = 1.0
    last_err: str = ""
    while time.monotonic() < deadline:
        try:
            r = requests.head(probe_url, timeout=5, allow_redirects=True)
            if r.status_code < 500:
                logger.info(f"net_resilience: network OK ({probe_url} -> {r.status_code})")
                return True
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
        time.sleep(delay)
        delay = min(delay * 1.5, 5.0)
    logger.warning(f"net_resilience: network still down after {timeout}s ({last_err})")
    return False
