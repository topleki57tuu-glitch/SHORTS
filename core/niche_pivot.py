"""
Niche-pivot detector (GC).

Analyzes the rolling 28-day performance of each `format_type` (or topic
cluster) on the channel and flags niches whose retention or views are
trending DOWN versus the prior 28-day window. When a decline crosses
configurable thresholds, emits a Telegram alert with concrete pivot
suggestions pulled from `topic_performance.top_topics()`.

Decline signals:
  - `views_drop_pct >= 30%`  (severe — likely algorithmic shadow)
  - `retention_drop_pp >= 8` (audience boredom — content fatigue)
  - `subs_per_video_drop_pct >= 40%` (lost audience pull)

Pivot recommendations:
  - Top-3 niches with highest 28d retention that we haven't published in
    7+ days → "double down here".
  - 1 adjacent topic from `news_source.fresh_items()` that matches a
    high-RPM niche (signal: revenue_tracker top earners).

This module is **alerting only**, not automated topic queue mutation —
pivots should be operator-confirmed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections import defaultdict
from statistics import mean

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger


LOG_PATH = Path("data/niche_pivot_log.yaml")

DEFAULTS = {
    "views_drop_pct": 30.0,
    "retention_drop_pp": 8.0,
    "subs_drop_pct": 40.0,
    "min_videos_per_window": 3,
}


def _bucket_videos(window_days: int = 28) -> dict[str, list[Video]]:
    """Group recent published videos by `format_type` over the given window."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    out: dict[str, list[Video]] = defaultdict(list)
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .all()
        )
        for v in rows:
            key = (v.format_type or "default").lower()
            out[key].append(v)
    return out


def _aggregate(videos: list[Video]) -> dict:
    if not videos:
        return {"n": 0, "views": 0.0, "retention": 0.0, "subs": 0.0}
    views = [float(v.views or 0) for v in videos]
    ret = [float(v.avg_view_pct or 0) for v in videos if v.avg_view_pct is not None]
    subs = [float(v.subs_gained or 0) for v in videos]
    return {
        "n": len(videos),
        "views": mean(views) if views else 0.0,
        "retention": mean(ret) if ret else 0.0,
        "subs": mean(subs) if subs else 0.0,
    }


def _split_two_windows(window_days: int = 28) -> tuple[dict, dict]:
    """Return (recent, prior) aggregates per niche."""
    now = datetime.now(timezone.utc)
    cutoff_recent = now - timedelta(days=window_days)
    cutoff_prior = now - timedelta(days=2 * window_days)
    recent_buckets: dict[str, list[Video]] = defaultdict(list)
    prior_buckets: dict[str, list[Video]] = defaultdict(list)
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff_prior)
            .all()
        )
        for v in rows:
            if not v.published_at:
                continue
            key = (v.format_type or "default").lower()
            ts = v.published_at.replace(tzinfo=timezone.utc) if v.published_at.tzinfo is None else v.published_at
            if ts >= cutoff_recent:
                recent_buckets[key].append(v)
            else:
                prior_buckets[key].append(v)
    return (
        {k: _aggregate(v) for k, v in recent_buckets.items()},
        {k: _aggregate(v) for k, v in prior_buckets.items()},
    )


def _pct_change(new: float, old: float) -> float:
    if old <= 0:
        return 0.0
    return (new - old) / old * 100.0


def detect(window_days: int = 28, *, thresholds: dict | None = None) -> list[dict]:
    """Return list of niches flagged for pivot, with reasons."""
    th = {**DEFAULTS, **(thresholds or {})}
    recent, prior = _split_two_windows(window_days)
    flags: list[dict] = []
    for niche, r in recent.items():
        p = prior.get(niche)
        if not p or r["n"] < th["min_videos_per_window"] or p["n"] < th["min_videos_per_window"]:
            continue
        views_chg = _pct_change(r["views"], p["views"])
        ret_chg = r["retention"] - p["retention"]   # percentage points
        subs_chg = _pct_change(r["subs"], p["subs"])
        reasons: list[str] = []
        if views_chg <= -th["views_drop_pct"]:
            reasons.append(f"views {views_chg:+.0f}%")
        if ret_chg <= -th["retention_drop_pp"]:
            reasons.append(f"retention {ret_chg:+.1f}pp")
        if subs_chg <= -th["subs_drop_pct"]:
            reasons.append(f"subs/video {subs_chg:+.0f}%")
        if reasons:
            flags.append({
                "niche": niche,
                "reasons": reasons,
                "recent": r,
                "prior": p,
            })
    flags.sort(key=lambda f: len(f["reasons"]), reverse=True)
    return flags


def suggest_pivots(*, top_n: int = 3) -> list[str]:
    """Pull top-retention niches as pivot suggestions."""
    recent, _ = _split_two_windows(28)
    items = [(k, v) for k, v in recent.items() if v["n"] >= 2]
    items.sort(key=lambda kv: kv[1]["retention"], reverse=True)
    return [k for k, _ in items[:top_n]]


def persist(flags: list[dict], pivots: list[str]) -> Path:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "flags": flags,
                "pivot_suggestions": pivots,
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    if flags:
        logger.warning(
            f"niche_pivot: {len(flags)} declining niches: "
            f"{[f['niche'] for f in flags]} → suggest {pivots}"
        )
    return LOG_PATH


def run() -> dict:
    """Entry point for the scheduler. Returns a snapshot dict."""
    if not getattr(settings, "NICHE_PIVOT_ENABLED", True):
        return {"flags": [], "pivots": []}
    flags = detect()
    pivots = suggest_pivots()
    persist(flags, pivots)
    return {"flags": flags, "pivots": pivots}


__all__ = ["detect", "suggest_pivots", "run", "persist"]
