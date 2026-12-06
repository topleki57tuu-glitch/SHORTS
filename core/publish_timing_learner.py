"""
Learn-from-data publish-timing windows.

`publish_timing.py` schedules new uploads inside `PUBLISH_PEAK_WINDOWS` from
config — a sensible default but channel-specific peak hours can be very
different. This module mines our own historical data to discover the hour-of-
day buckets where our videos performed best, and writes the result to
`data/peak_hours_learned.json`. The picker reads this file and biases the
window selection toward the learned top buckets.

Scoring: avg views per hour bucket (local timezone). We need at least
MIN_VIDEOS_PER_HOUR samples in a bucket before trusting it.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from config import settings
from core.db import db
from core.logger import logger
from core.models import Video


STORE = settings.PROJECT_ROOT / "data" / "peak_hours_learned.json"
MIN_VIDEOS_PER_HOUR = 2          # too noisy below this
TOP_HOURS_TO_KEEP = 6            # output up to this many peak hours


def _local_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(settings.PUBLISH_TIMEZONE)
    except Exception:
        return timezone.utc


def compute_hourly_performance() -> dict[int, dict]:
    """Return {hour_local: {n, avg_views, median_views, total_views}}.

    Hour-of-day is in the configured local timezone. Includes only videos that
    have at least some views (>0).
    """
    tz = _local_tz()
    by_hour: dict[int, list[int]] = defaultdict(list)

    with db.get_session() as s:
        rows = s.query(Video.published_at, Video.views).filter(
            Video.published_at.isnot(None)
        ).filter(Video.views.isnot(None)).all()

    for pub, views in rows:
        try:
            if pub.tzinfo is None:
                pub = pub.replace(tzinfo=timezone.utc)
            local = pub.astimezone(tz)
            v = int(views or 0)
            if v <= 0:
                continue
            by_hour[local.hour].append(v)
        except Exception:
            continue

    out: dict[int, dict] = {}
    for hr, vs in by_hour.items():
        if len(vs) < 1:
            continue
        out[hr] = {
            "n": len(vs),
            "avg_views": round(sum(vs) / len(vs), 1),
            "median_views": float(statistics.median(vs)),
            "total_views": int(sum(vs)),
        }
    return out


def _format_window(hour: int) -> str:
    """Return a 1-hour publish window centred on `hour`, like '14:00-14:59'."""
    return f"{hour:02d}:00-{hour:02d}:59"


def learn_peak_slots() -> dict:
    """Compute and persist learned peak windows. Returns the saved payload."""
    perf = compute_hourly_performance()
    # Need enough buckets with samples to make a confident decision.
    eligible = {hr: d for hr, d in perf.items() if d["n"] >= MIN_VIDEOS_PER_HOUR}
    if len(eligible) < 3:
        logger.info(
            f"publish_timing_learner: only {len(eligible)} hours have "
            f"≥{MIN_VIDEOS_PER_HOUR} samples; keeping config windows"
        )
        payload = {"learned": False, "perf": perf, "windows": []}
        _save(payload)
        return payload

    ranked = sorted(eligible.items(), key=lambda kv: kv[1]["avg_views"], reverse=True)
    top = ranked[: TOP_HOURS_TO_KEEP]
    windows = [_format_window(hr) for hr, _ in sorted(top, key=lambda kv: kv[0])]

    payload = {
        "learned": True,
        "computed_at": datetime.now(timezone.utc).isoformat(),
        "windows": windows,
        "top_hours": [{"hour": hr, **d} for hr, d in top],
        "perf": perf,
    }
    _save(payload)
    logger.info(
        f"publish_timing_learner: learned peak windows = {windows} "
        f"(from {len(eligible)} eligible hour buckets)"
    )
    return payload


def _save(payload: dict) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_learned_windows() -> list[str] | None:
    """Return the learned window strings if available + the learner has converged."""
    if not STORE.exists():
        return None
    try:
        payload = json.loads(STORE.read_text(encoding="utf-8"))
        if not payload.get("learned"):
            return None
        wins = payload.get("windows") or []
        return wins or None
    except Exception:
        return None
