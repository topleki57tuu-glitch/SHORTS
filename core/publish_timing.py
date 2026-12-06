"""
Smart publish timing.

For each new publish task, compute the next slot inside a peak window in the
configured timezone, spaced at least PUBLISH_MIN_GAP_MINUTES apart from the
last scheduled publish. Returns a UTC datetime.

If the current time is already inside a peak window AND the gap rule allows,
returns "now" so we don't unnecessarily defer.
"""

from __future__ import annotations
import datetime as _dt

from config import settings
from core.logger import logger


def _tz():
    """Return tzinfo for the configured local timezone."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(settings.PUBLISH_TIMEZONE)
    except Exception as e:
        logger.warning(f"publish_timing: tz load failed ({e}); using UTC")
        return _dt.timezone.utc


def _parse_windows() -> list[tuple[_dt.time, _dt.time]]:
    # Prefer learned windows when the publish-timing learner has converged on
    # this channel's actual peak hours. Falls through to config defaults.
    raw_source = settings.PUBLISH_PEAK_WINDOWS or ""
    if getattr(settings, "LEARNED_TIMING_ENABLED", True):
        try:
            from core.publish_timing_learner import load_learned_windows
            learned = load_learned_windows()
            if learned:
                raw_source = ",".join(learned)
                logger.debug(f"publish_timing: using learned windows {learned}")
        except Exception as e:
            logger.debug(f"publish_timing: learned windows skipped ({e})")

    out = []
    for raw in raw_source.split(","):
        raw = raw.strip()
        if not raw or "-" not in raw:
            continue
        try:
            a, b = raw.split("-", 1)
            ah, am = (int(x) for x in a.strip().split(":"))
            bh, bm = (int(x) for x in b.strip().split(":"))
            out.append((_dt.time(ah, am), _dt.time(bh, bm)))
        except Exception:
            continue
    return out or [(_dt.time(18, 0), _dt.time(22, 0))]


def _in_window(dt_local: _dt.datetime, windows) -> bool:
    t = dt_local.time()
    for s, e in windows:
        if s <= e:
            if s <= t <= e:
                return True
        else:  # overnight window
            if t >= s or t <= e:
                return True
    return False


def _next_window_start(dt_local: _dt.datetime, windows) -> _dt.datetime:
    """Find earliest peak slot >= dt_local."""
    cur = dt_local
    for _ in range(8):  # search up to 8 days ahead
        for s, e in windows:
            cand = cur.replace(hour=s.hour, minute=s.minute, second=0, microsecond=0)
            if cand >= dt_local and _in_window(cand, windows):
                return cand
        cur = (cur + _dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return dt_local  # fallback: now


def _last_scheduled_publish(session) -> _dt.datetime | None:
    from core.models import Task
    rows = (
        session.query(Task)
        .filter(Task.task_type == "publish")
        .filter(Task.run_after.isnot(None))
        .order_by(Task.run_after.desc())
        .limit(1)
        .all()
    )
    return rows[0].run_after if rows else None


def _publishes_in_window(session, window_start_utc: _dt.datetime,
                         window_end_utc: _dt.datetime) -> int:
    """Count publish tasks already scheduled inside [window_start, window_end]."""
    from core.models import Task
    return (
        session.query(Task)
        .filter(Task.task_type == "publish")
        .filter(Task.run_after.isnot(None))
        .filter(Task.run_after >= window_start_utc)
        .filter(Task.run_after <= window_end_utc)
        .count()
    )


def _current_window_bounds(now_local: _dt.datetime, windows) -> tuple | None:
    """Return (start_local, end_local) for the peak window containing
    `now_local`, or None if outside any window."""
    for s, e in windows:
        if s <= now_local.time() <= e:
            return (
                now_local.replace(hour=s.hour, minute=s.minute, second=0, microsecond=0),
                now_local.replace(hour=e.hour, minute=e.minute, second=59, microsecond=999_999),
            )
    return None


def compute_run_after(now_utc: _dt.datetime | None = None) -> _dt.datetime | None:
    """Return UTC datetime for next allowed publish slot, or None for "run now"."""
    if not getattr(settings, "SMART_PUBLISH_ENABLED", True):
        return None

    tz = _tz()
    now_utc = now_utc or _dt.datetime.now(_dt.timezone.utc)
    now_local = now_utc.astimezone(tz)
    windows = _parse_windows()
    gap = _dt.timedelta(minutes=int(settings.PUBLISH_MIN_GAP_MINUTES or 0))

    # Anchor: in peak now -> candidate is "now". Else next window start.
    if _in_window(now_local, windows):
        candidate_local = now_local
    else:
        candidate_local = _next_window_start(now_local, windows)

    # Apply gap from last scheduled publish.
    from core.db import db
    with db.get_session() as session:
        last_ra = _last_scheduled_publish(session)

        # Burst publish: when we're inside a peak window AND fewer than
        # PUBLISH_BURST_COUNT publishes are already queued in this same
        # window, override the gap with the smaller PUBLISH_BURST_GAP_MIN.
        # YouTube's algorithm has been observed to bundle same-channel
        # Shorts published close together inside a watch session; we
        # exploit that by stacking 2-3 in one peak rather than 1-per-peak.
        burst_count = int(getattr(settings, "PUBLISH_BURST_COUNT", 1) or 1)
        burst_gap_min = int(getattr(settings, "PUBLISH_BURST_GAP_MIN", 8) or 8)
        if burst_count > 1 and _in_window(now_local, windows):
            wb = _current_window_bounds(now_local, windows)
            if wb:
                ws_local, we_local = wb
                ws_utc = ws_local.astimezone(_dt.timezone.utc).replace(tzinfo=None)
                we_utc = we_local.astimezone(_dt.timezone.utc).replace(tzinfo=None)
                already = _publishes_in_window(session, ws_utc, we_utc)
                if already < burst_count:
                    gap = _dt.timedelta(minutes=burst_gap_min)
                    logger.info(
                        f"publish_timing: burst slot ({already + 1}/{burst_count}) "
                        f"in current peak window — gap reduced to {burst_gap_min}min"
                    )

    if last_ra:
        last_ra_local = last_ra.replace(tzinfo=_dt.timezone.utc).astimezone(tz)
        min_next = last_ra_local + gap
        if candidate_local < min_next:
            candidate_local = min_next
            # If gap pushed us out of any peak window, jump to next window start.
            if not _in_window(candidate_local, windows):
                candidate_local = _next_window_start(candidate_local, windows)

    # If candidate is "now" (within ~30s), don't bother saving a run_after.
    if (candidate_local - now_local).total_seconds() <= 30:
        return None

    return candidate_local.astimezone(_dt.timezone.utc).replace(tzinfo=None)
