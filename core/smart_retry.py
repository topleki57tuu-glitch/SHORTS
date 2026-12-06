"""
Smart retry with exponential backoff (HG).

The pipeline already auto-retries failed tasks (`task.retry_count <
RETRY_ATTEMPTS`). This module makes retries **smarter** by:

  - Setting `task.run_after` to (now + base × 2^(attempt-1)) ± jitter so
    failing tasks don't thrash the worker.
  - Classifying error messages into retry buckets:
      * `transient` (network / 5xx / rate-limit) → standard backoff
      * `quota` (YouTube DAILY quota) → defer until 00:10 UTC next day
      * `permanent` (4xx / validation) → give up immediately (set status
        to "failed" without consuming retries)
  - Bounding the maximum wait time (default 6h) so a poison task doesn't
    drift forever.
"""
from __future__ import annotations

import random
import re
from datetime import datetime, timedelta, timezone

from core.logger import logger


BASE_DELAY_SEC = 60.0
MAX_DELAY_SEC = 6 * 3600.0
JITTER_FRAC = 0.20    # ±20% jitter

# Patterns → bucket. Order matters — first match wins.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("quota",     re.compile(r"\bquota(\s+exceeded)?\b|dailyLimitExceeded", re.I)),
    ("permanent", re.compile(r"\b(403\b.*forbidden|401\b|invalidArgument|"
                             r"badRequest|brand_safe blocked|QG rejected|"
                             r"403\s+forbidden|budget_guard|dedup_topic\s+blocked)\b", re.I)),
    ("transient", re.compile(r"\b(429|5\d\d|timeout|connectionerror|"
                             r"timed out|reset by peer)\b", re.I)),
]


def classify(error: str | None) -> str:
    """Classify error message → 'transient' | 'quota' | 'permanent' | 'unknown'."""
    if not error:
        return "unknown"
    for name, pat in _PATTERNS:
        if pat.search(error):
            return name
    return "unknown"


def backoff_seconds(attempt: int, *, base: float = BASE_DELAY_SEC,
                    max_s: float = MAX_DELAY_SEC) -> float:
    """Exponential backoff with jitter. attempt = 1-based."""
    a = max(1, int(attempt))
    raw = base * (2 ** (a - 1))
    raw = min(raw, max_s)
    jitter = raw * JITTER_FRAC * (random.random() * 2 - 1)
    return max(1.0, raw + jitter)


def next_run_at(*, attempt: int, error: str | None,
                now: datetime | None = None) -> datetime | None:
    """Compute the next `task.run_after` value, or None if 'permanent'.

    For 'quota' bucket: defer until 00:10 UTC tomorrow (YouTube quota reset).
    For 'permanent': returns None to signal abort.
    Otherwise: exponential backoff from `now`.
    """
    now = now or datetime.now(timezone.utc)
    kind = classify(error)
    if kind == "permanent":
        return None
    if kind == "quota":
        tomorrow = (now + timedelta(days=1)).replace(
            hour=0, minute=10, second=0, microsecond=0,
        )
        return tomorrow
    delay = backoff_seconds(attempt)
    return now + timedelta(seconds=delay)


def apply(task, *, error: str | None) -> str:
    """Mutate a Task instance with the retry decision. Returns the kind.

    Caller still owns the session commit. Does not touch
    `task.retry_count` — that's incremented by the pipeline.
    """
    kind = classify(error)
    attempt = int(getattr(task, "retry_count", 0) or 0) + 1
    if kind == "permanent":
        task.status = "failed"
        logger.warning(
            f"smart_retry: task {getattr(task, 'id', '?')} permanent — give up "
            f"(err: {(error or '')[:80]!r})"
        )
        return kind
    nxt = next_run_at(attempt=attempt, error=error)
    if nxt is not None:
        task.run_after = nxt
        task.status = "pending"
        logger.info(
            f"smart_retry: task {getattr(task, 'id', '?')} {kind} → "
            f"retry at {nxt.isoformat()} (attempt {attempt})"
        )
    return kind


__all__ = ["classify", "backoff_seconds", "next_run_at", "apply"]
