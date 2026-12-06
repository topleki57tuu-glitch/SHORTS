"""
In-process circuit breaker for fragile external providers (Pexels, Pixabay,
YouTube Data API, etc).

Goal: when a provider has been failing repeatedly within a short window, stop
hammering it for a cooldown period — pipeline routes around it via fallbacks
and resumes once the cooldown passes. Saves quota, latency, and log noise.

Usage:
    from core.circuit_breaker import breaker

    if breaker.is_open("pexels"):
        raise RuntimeError("pexels: circuit open")
    try:
        result = call_pexels(...)
        breaker.record_success("pexels")
    except Exception:
        breaker.record_failure("pexels")
        raise

The breaker is intentionally simple — no half-open probes, just a sliding
window of recent failures + a hard cooldown. State is in-memory per process,
which is fine for a single-pipeline machine.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from core.logger import logger


@dataclass
class _State:
    failures: deque = field(default_factory=deque)  # type: ignore[type-arg]
    open_until: float = 0.0


class CircuitBreaker:
    def __init__(
        self,
        *,
        threshold: int = 3,
        window_s: float = 600.0,
        cooldown_s: float = 1800.0,
    ):
        self.threshold = threshold
        self.window_s = window_s
        self.cooldown_s = cooldown_s
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()

    def is_open(self, key: str) -> bool:
        with self._lock:
            st = self._states.get(key)
            if not st:
                return False
            return time.time() < st.open_until

    def record_success(self, key: str) -> None:
        with self._lock:
            st = self._states.get(key)
            if st:
                st.failures.clear()
                st.open_until = 0.0

    def record_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            st = self._states.setdefault(key, _State())
            st.failures.append(now)
            # Drop failures outside the sliding window.
            while st.failures and (now - st.failures[0]) > self.window_s:
                st.failures.popleft()
            if len(st.failures) >= self.threshold and now >= st.open_until:
                st.open_until = now + self.cooldown_s
                logger.warning(
                    f"circuit_breaker: '{key}' OPEN for "
                    f"{int(self.cooldown_s)}s after {self.threshold} fails "
                    f"in {int(self.window_s)}s"
                )

    def status(self) -> dict[str, dict]:
        """Snapshot of current state — for /health endpoints + logging."""
        now = time.time()
        with self._lock:
            return {
                key: {
                    "open": now < st.open_until,
                    "open_for_s": max(0, int(st.open_until - now)),
                    "recent_failures": len(st.failures),
                }
                for key, st in self._states.items()
            }


# Process-wide singleton — same instance across imports.
breaker = CircuitBreaker()
