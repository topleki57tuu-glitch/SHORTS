"""
Revenue-per-video tracker (FF).

Pulls per-video monetization metrics from YouTube Analytics API
(`estimatedRevenue`, `cpm`, `playbackBasedCpm`, `monetizedPlaybacks`) and
stores them in `data/revenue_log.yaml` keyed by external_id. Used by:

  - The weekly report to surface "top earners this week".
  - Sponsor-slot eligibility (`core.sponsor_slot`) — only videos with
    decent monetized-playback ratios are pitched to sponsors.
  - Topic-performance loop — feed RPM into topic ranking (a 50% retention
    topic that earns $5 RPM beats an 80% topic earning $0.50).

Requires the `https://www.googleapis.com/auth/yt-analytics-monetary.readonly`
OAuth scope. Falls back silently when missing — module is fail-open.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger


LOG_PATH = Path("data/revenue_log.yaml")
METRICS = "estimatedRevenue,monetizedPlaybacks,playbackBasedCpm,cpm,adImpressions"
MIN_AGE_HOURS = 48  # YouTube revenue data lags ~24-48h
MAX_PER_RUN = 30


def _load() -> dict:
    if not LOG_PATH.exists():
        return {"videos": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"videos": {}}
    except Exception:
        return {"videos": {}}


def _save(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def get(video_id: str) -> dict | None:
    return _load().get("videos", {}).get(video_id)


def record(video_id: str, row: dict) -> None:
    data = _load()
    data.setdefault("videos", {})[video_id] = {
        **row,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    _save(data)


def _eligible_videos(*, limit: int) -> list[Video]:
    """Pull recently published videos with external_id, oldest-first."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MIN_AGE_HOURS)
    horizon = datetime.now(timezone.utc) - timedelta(days=30)
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at.isnot(None))
            .filter(Video.published_at <= cutoff)
            .filter(Video.published_at >= horizon)
            .order_by(Video.published_at.desc())
            .limit(limit)
            .all()
        )
        return rows


def _fetch_one(analytics, video_id: str) -> dict | None:
    """Hit the YT Analytics report endpoint for one video."""
    try:
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=30)
        resp = analytics.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics=METRICS,
            filters=f"video=={video_id}",
        ).execute()
        rows = resp.get("rows") or []
        if not rows:
            return None
        headers = [h["name"] for h in resp.get("columnHeaders", [])]
        return dict(zip(headers, rows[0]))
    except Exception as e:
        logger.debug(f"revenue_tracker: fetch failed for {video_id} ({e})")
        return None


def _get_analytics_client():
    try:
        from core.youtube_analytics import get_client
        return get_client()
    except Exception as e:
        logger.debug(f"revenue_tracker: analytics client unavailable ({e})")
        return None


async def refresh(*, max_videos: int = MAX_PER_RUN) -> int:
    """Refresh revenue metrics for up to `max_videos` recent videos.

    Returns the number of videos updated.
    """
    if not getattr(settings, "REVENUE_TRACKER_ENABLED", True):
        return 0
    videos = await asyncio.to_thread(_eligible_videos, limit=max_videos)
    if not videos:
        return 0
    analytics = await asyncio.to_thread(_get_analytics_client)
    if not analytics:
        return 0
    updated = 0
    for v in videos:
        row = await asyncio.to_thread(_fetch_one, analytics, v.external_id)
        if not row:
            continue
        record(v.external_id, {
            **row,
            "topic": v.topic,
            "video_id": v.external_id,
        })
        updated += 1
    if updated:
        logger.info(f"revenue_tracker: refreshed {updated} videos")
    return updated


def top_earners(n: int = 10, *, days: int = 30) -> list[dict]:
    """Return the top-N earners by estimatedRevenue from the local log."""
    data = _load().get("videos", {})
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows: list[dict] = []
    for vid, r in data.items():
        try:
            fetched = datetime.fromisoformat(r.get("fetched_at", ""))
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=timezone.utc)
            if fetched < cutoff:
                continue
        except Exception:
            pass
        try:
            rev = float(r.get("estimatedRevenue") or 0.0)
        except (TypeError, ValueError):
            rev = 0.0
        rows.append({**r, "_revenue": rev})
    rows.sort(key=lambda x: x["_revenue"], reverse=True)
    return rows[:n]


__all__ = ["refresh", "record", "get", "top_earners"]
