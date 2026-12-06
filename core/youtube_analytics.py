"""
YouTube Analytics API fetcher: retention + CTR for your own videos.

Requires OAuth scope `yt-analytics.readonly`. If the existing `youtube_token.pickle`
was created before this scope was added, delete it and re-auth on next upload.

Usage:
    from core.youtube_analytics import fetch_retention
    data = fetch_retention(["VIDEO_ID_1", "VIDEO_ID_2"])
    # -> {"VIDEO_ID_1": {"views": 412, "avg_view_duration": 21.4,
    #                    "avg_view_percentage": 68.2, "subscribers_gained": 3}, ...}
"""

import time
from datetime import date, timedelta

from core.logger import logger


TTL_SECONDS = 1800  # 30 minutes; analytics data updates slowly
_cache: dict[str, dict] = {}


def _service():
    """Build a youtubeAnalytics v2 client from the existing OAuth creds."""
    from googleapiclient.discovery import build
    from core.youtube_publisher import youtube_publisher

    # Ensure base creds are loaded (lazy in the publisher).
    youtube_publisher._get_service()

    # Pull the pickled creds.
    import pickle
    from core.youtube_publisher import TOKEN_FILE
    with open(TOKEN_FILE, "rb") as f:
        creds = pickle.load(f)
    return build("youtubeAnalytics", "v2", credentials=creds)


def get_client():
    """Public accessor for the YouTube Analytics client.

    Thin wrapper over ``_service()`` exposed under a stable name. Callers
    (``core.revenue_tracker._get_analytics_client``) import this and treat
    any exception as "client unavailable". Returns ``None`` rather than
    raising so callers do not need a try/except on the import alone.
    """
    try:
        return _service()
    except Exception:
        return None


def _has_analytics_scope() -> bool:
    try:
        import pickle
        from core.youtube_publisher import TOKEN_FILE
        with open(TOKEN_FILE, "rb") as f:
            creds = pickle.load(f)
        scopes = getattr(creds, "scopes", None) or []
        return any("yt-analytics" in s for s in scopes)
    except Exception:
        return False


def fetch_retention(external_ids: list[str], days: int = 30, force: bool = False) -> dict[str, dict]:
    """Return per-video analytics, cached for TTL_SECONDS.

    On missing scope / API error we return whatever is cached (possibly empty).
    """
    now = time.time()
    ext = [e for e in external_ids if e and not e.startswith("DRYRUN-")]
    if not ext:
        return {}

    fresh, stale = {}, []
    for eid in ext:
        c = _cache.get(eid)
        if c and not force and now - c["fetched_at"] < TTL_SECONDS:
            fresh[eid] = c["data"]
        else:
            stale.append(eid)
    if not stale:
        return fresh

    if not _has_analytics_scope():
        logger.warning(
            "YouTube Analytics scope missing. Delete youtube_token.pickle and re-run "
            "an upload to re-consent with the new scope."
        )
        return fresh

    end = date.today()
    start = end - timedelta(days=max(1, days))

    try:
        svc = _service()
        # One request covers all videos via filter.
        resp = svc.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="views,averageViewDuration,averageViewPercentage,subscribersGained",
            dimensions="video",
            filters="video==" + ",".join(stale),
            maxResults=200,
        ).execute()

        headers = [h["name"] for h in resp.get("columnHeaders", [])]
        idx = {h: headers.index(h) for h in headers}
        rows = resp.get("rows", []) or []
        seen = set()
        for row in rows:
            eid = row[idx["video"]]
            seen.add(eid)
            data = {
                "views": int(row[idx["views"]] or 0),
                "avg_view_duration": float(row[idx["averageViewDuration"]] or 0.0),
                "avg_view_percentage": float(row[idx["averageViewPercentage"]] or 0.0),
                "subscribers_gained": int(row[idx.get("subscribersGained", -1)] or 0)
                if "subscribersGained" in idx else 0,
            }
            _cache[eid] = {"data": data, "fetched_at": now}
            fresh[eid] = data

        # Cache zero rows for ids returned empty (so we don't retry every call).
        empty = {"views": 0, "avg_view_duration": 0.0,
                 "avg_view_percentage": 0.0, "subscribers_gained": 0}
        for eid in stale:
            if eid not in seen:
                _cache[eid] = {"data": empty.copy(), "fetched_at": now}
                fresh[eid] = empty.copy()
    except Exception as e:
        logger.warning(f"YouTube Analytics fetch failed ({e})")

    return fresh


# --------------- Retention curve (per-video, time-resolved) ---------------

# Separate cache because the curve query is per-video (filter must be
# single-video for the `elapsedVideoTimeRatio` dimension to make sense),
# 100x heavier than the aggregate query, and refreshes much more slowly
# on YT's side (~hours).
_CURVE_TTL_SECONDS = 3600 * 6  # 6 hours
_curve_cache: dict[str, dict] = {}


def fetch_retention_curve(
    external_id: str, *, days: int = 30, force: bool = False
) -> list[dict] | None:
    """Time-resolved audience-retention curve for a single video.

    Returns a list of ``{"t_pct": float, "watch_ratio": float}`` points or
    ``None`` if no data is available (video too new, no analytics scope,
    API error). YT Analytics samples the video at ~100 equally-spaced
    points (``elapsedVideoTimeRatio`` 0.00 .. 1.00). On a 30s Short
    that's ~1 sample per 300ms — plenty for a visual overlay.

    Cached for :data:`_CURVE_TTL_SECONDS`. Single-video filter means we
    pay one round-trip per video, but the dashboard timeline view is
    one-video-at-a-time so this is fine. Bulk batching (one query per
    eid) is rate-limit-safe at our scale (≤ a few hundred videos).
    """
    eid = (external_id or "").strip()
    if not eid:
        return None

    now = time.time()
    c = _curve_cache.get(eid)
    if c and not force and now - c["fetched_at"] < _CURVE_TTL_SECONDS:
        return c["data"]

    if not _has_analytics_scope():
        return None

    end = date.today()
    start = end - timedelta(days=max(1, days))
    try:
        svc = _service()
        resp = svc.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            # `audienceWatchRatio` is the only metric that pairs with
            # `elapsedVideoTimeRatio` — gives us the % of viewers still
            # watching at each elapsed timestamp.
            metrics="audienceWatchRatio,relativeRetentionPerformance",
            dimensions="elapsedVideoTimeRatio",
            filters=f"video=={eid}",
            maxResults=200,
        ).execute()
        rows = resp.get("rows", []) or []
        if not rows:
            _curve_cache[eid] = {"data": None, "fetched_at": now}
            return None
        headers = [h["name"] for h in resp.get("columnHeaders", [])]
        idx_t = headers.index("elapsedVideoTimeRatio")
        idx_w = headers.index("audienceWatchRatio")
        try:
            idx_r = headers.index("relativeRetentionPerformance")
        except ValueError:
            idx_r = None
        points: list[dict] = []
        for row in rows:
            try:
                t_ratio = float(row[idx_t])
                wr = float(row[idx_w])
            except (TypeError, ValueError):
                continue
            pt = {"t_pct": round(t_ratio * 100, 2),
                  "watch_ratio": round(wr, 4)}
            if idx_r is not None:
                try:
                    pt["rel_perf"] = round(float(row[idx_r]), 4)
                except (TypeError, ValueError):
                    pass
            points.append(pt)
        points.sort(key=lambda p: p["t_pct"])
        _curve_cache[eid] = {"data": points, "fetched_at": now}
        return points
    except Exception as e:
        # Don't spam — same video usually fails the same way until data
        # accumulates. Cache empty so we don't retry every refresh.
        logger.debug(f"fetch_retention_curve({eid}): {e}")
        _curve_cache[eid] = {"data": None, "fetched_at": now}
        return None
