"""
Outbound-call rate limiter (token bucket).

Wraps fragile external endpoints — Telegram Bot API, YouTube Data API,
LLM providers — so we never burst over the documented soft limits and
trigger 429/FloodWait. Each key has its own bucket; tokens refill at
`rate / per_seconds` per second.

Usage:
    from core.rate_limit import limiter
    limiter.acquire("telegram_global", rate=25, per_seconds=1.0)
    requests.post(...)

Or as a decorator:
    @rate_limited("telegram_global", rate=25, per_seconds=1.0)
    def send_message(...): ...

Telegram-specific helpers (`telegram_global`, `telegram_chat:<id>`) and
YouTube quota tracking integrate with the limiter and with
`core.cost_tracker.track_youtube_quota` when relevant.
"""
from __future__ import annotations

import functools
import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    capacity: float
    tokens: float
    fill_per_s: float
    last_refill: float


class RateLimiter:
    """Per-key token bucket with thread-safe acquire(blocking)."""

    def __init__(self):
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def _bucket(self, key: str, rate: float, per_seconds: float) -> _Bucket:
        capacity = max(1.0, float(rate))
        fill = max(0.0001, float(rate) / max(0.001, float(per_seconds)))
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                b = _Bucket(
                    capacity=capacity,
                    tokens=capacity,
                    fill_per_s=fill,
                    last_refill=time.monotonic(),
                )
                self._buckets[key] = b
            else:
                # Allow live-tuning of rate.
                b.capacity = capacity
                b.fill_per_s = fill
            return b

    def acquire(
        self, key: str, *, rate: float, per_seconds: float = 1.0,
        cost: float = 1.0, max_wait_s: float = 60.0,
    ) -> float:
        """Block until `cost` tokens are available. Returns the wait time in
        seconds.

        Capped at `max_wait_s`: if the wait would exceed that, we sleep the
        cap, return, and let the caller proceed (tokens will go negative —
        on the next call we wait the residual). This avoids deadlocking the
        whole pipeline on a misconfigured quota.
        """
        b = self._bucket(key, rate, per_seconds)
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - b.last_refill
                if elapsed > 0:
                    b.tokens = min(b.capacity, b.tokens + elapsed * b.fill_per_s)
                    b.last_refill = now
                if b.tokens >= cost:
                    b.tokens -= cost
                    return waited
                # Compute how long until we'd have enough tokens.
                deficit = cost - b.tokens
                wait = deficit / b.fill_per_s
            wait = min(wait, max_wait_s - waited, 5.0)
            if wait <= 0:
                # Past the cap — give up the lock and proceed; the bucket is
                # left negative so the next caller will wait the residual.
                with self._lock:
                    b.tokens -= cost
                return waited
            time.sleep(wait)
            waited += wait

    def status(self) -> dict[str, dict]:
        """Snapshot of current bucket levels — for /health endpoints."""
        out: dict[str, dict] = {}
        with self._lock:
            now = time.monotonic()
            for key, b in self._buckets.items():
                elapsed = now - b.last_refill
                tokens = min(b.capacity, b.tokens + elapsed * b.fill_per_s)
                out[key] = {
                    "tokens": round(tokens, 2),
                    "capacity": round(b.capacity, 2),
                    "fill_per_s": round(b.fill_per_s, 4),
                }
        return out


# Process-wide singleton.
limiter = RateLimiter()


def rate_limited(key: str, *, rate: float, per_seconds: float = 1.0,
                 cost: float = 1.0):
    """Decorator wrapping a sync function with token-bucket throttling."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            limiter.acquire(key, rate=rate, per_seconds=per_seconds, cost=cost)
            return fn(*args, **kwargs)
        return wrapper
    return deco
