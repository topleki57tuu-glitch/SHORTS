"""
Persist YouTube Analytics + Data API stats into the `videos` table so they're
queryable without API calls (dashboards, smart B-roll matching, dedup).

Combines two sources:
  - youtube_stats.fetch_stats   — viewCount / likeCount / commentCount (Data API)
  - youtube_analytics.fetch_retention — averageViewPercentage, averageViewDuration,
                                        subscribersGained (Analytics API)

A separate Analytics report adds CTR + impressions where available (newer videos).
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

from core.db import db
from core.logger import logger
from core.models import Video, utcnow


def _fetch_ctr(external_ids: list[str], days: int = 90) -> dict[str, dict]:
    """Pull CTR + impressions per video via youtubeAnalytics. Best-effort."""
    out: dict[str, dict] = {}
    if not external_ids:
        return out
    try:
        from core.youtube_analytics import _service, _has_analytics_scope
        if not _has_analytics_scope():
            return out
        end = date.today()
        start = end - timedelta(days=max(1, days))
        svc = _service()
        # Thumbnail-impression metrics (`impressions`, `impressionsCtr`) are
        # channel-level only and reject `video` dimension for most channels.
        # Card metrics ARE available per-video for any channel — use those as
        # a CTR proxy (clicks on info cards correlate with engagement).
        resp = svc.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="cardImpressions,cardClickRate",
            dimensions="video",
            filters="video==" + ",".join(external_ids),
            maxResults=200,
        ).execute()
        headers = [h["name"] for h in resp.get("columnHeaders", [])]
        idx = {h: headers.index(h) for h in headers}
        for row in resp.get("rows", []) or []:
            eid = row[idx["video"]]
            out[eid] = {
                "impressions": int(row[idx.get("cardImpressions", -1)] or 0)
                    if "cardImpressions" in idx else 0,
                # cardClickRate is reported in percent (0..100); convert to 0..1.
                "ctr": float(row[idx.get("cardClickRate", -1)] or 0.0) / 100.0
                    if "cardClickRate" in idx else 0.0,
            }
    except Exception as e:
        # Channels under 1000 subs commonly get an empty / forbidden response here.
        logger.debug(f"analytics_persist: CTR query failed ({e})")
    return out


def refresh_video_analytics(only_recent_days: int | None = None) -> int:
    """Pull stats for every published video and persist into DB.

    `only_recent_days`: optionally restrict to videos published within last N days
    (saves quota on a backlog). Defaults to None = all videos with external_id.

    Returns the number of videos updated.
    """
    from core.youtube_stats import fetch_stats
    from core.youtube_analytics import fetch_retention

    with db.get_session() as session:
        q = session.query(Video).filter(Video.external_id.isnot(None))
        if only_recent_days is not None:
            from datetime import datetime, timezone
            cutoff = datetime.now(timezone.utc) - timedelta(days=only_recent_days)
            q = q.filter(
                (Video.published_at.is_(None)) | (Video.published_at >= cutoff)
            )
        videos = q.all()
        rows = [(v.id, v.external_id) for v in videos
                if v.external_id and not v.external_id.startswith("DRYRUN-")]

    if not rows:
        return 0

    eids = [eid for _, eid in rows]
    stats = fetch_stats(eids)
    retention = fetch_retention(eids, days=90)
    ctr_map = _fetch_ctr(eids, days=90)

    updated = 0
    with db.get_session() as session:
        for vid_id, eid in rows:
            video = session.get(Video, vid_id)
            if video is None:
                continue
            s = stats.get(eid, {}) or {}
            r = retention.get(eid, {}) or {}
            c = ctr_map.get(eid, {}) or {}

            # Only update if we have at least one fresh signal.
            views = int(s.get("viewCount", 0) or 0)
            ret_pct = float(r.get("avg_view_percentage", 0.0) or 0.0)
            if views == 0 and ret_pct == 0.0 and not c:
                continue

            video.views = views or video.views
            video.likes = int(s.get("likeCount", 0) or 0) or video.likes
            video.comments_count = int(s.get("commentCount", 0) or 0) or video.comments_count
            if ret_pct > 0:
                video.avg_view_pct = ret_pct
            avd = float(r.get("avg_view_duration", 0.0) or 0.0)
            if avd > 0:
                video.avg_view_duration_s = avd
            sg = int(r.get("subscribers_gained", 0) or 0)
            if sg:
                video.subs_gained = sg
            if c.get("ctr", 0):
                video.ctr = c["ctr"]
            if c.get("impressions", 0):
                video.impressions = c["impressions"]
            video.analytics_fetched_at = utcnow()
            updated += 1
        session.commit()

    logger.info(f"analytics_persist: updated {updated}/{len(rows)} videos")

    # Close the analytics → bandit feedback loop. Each retention-aware
    # bandit recomputes its weights from the freshly-written
    # ``avg_view_pct`` / ``subs_gained`` numbers. Best-effort.
    if updated:
        try:
            from core.bandit_feedback import refresh_all as _bandit_refresh
            _bandit_refresh()
        except Exception as e:
            logger.debug(f"bandit_feedback: skipped ({e})")

        # Run the regression guard after we've actually written fresh
        # retention numbers — there's no point comparing cohorts when
        # the analytics table didn't change. Best-effort, never raises.
        try:
            from core.regression_guard import log_evaluation as _rg_log
            _rg_log()
        except Exception as e:
            logger.debug(f"regression_guard: skipped ({e})")

    return updated
