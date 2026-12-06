"""
Fetch view/like/comment counts for our uploaded videos via the YouTube Data API.
Reuses the OAuth token from youtube_publisher (scope `youtube` already includes read).
Cached in memory for `TTL_SECONDS` to limit API calls.

Resilience: wrapped in the global circuit breaker. After 3 fails in 600s
the call short-circuits to the in-memory cache for ``cooldown_s``,
which kills the log-spam loop we observed (258 timeout warnings / 24h
on a flaky network) without losing recent stats.
"""

import time

from core.circuit_breaker import breaker
from core.logger import logger


TTL_SECONDS = 300  # 5 minutes
_BREAKER_KEY = "youtube_stats"
# Rate-limit: at most one WARNING per failure key per RATE_LIMIT_S window.
# All subsequent failures of the same shape inside the window go to DEBUG.
_RATE_LIMIT_S = 300
_last_warned: dict[str, float] = {}
_cache: dict[str, dict] = {}  # external_id -> {data, fetched_at}


def _log_failure(err: Exception) -> None:
    """Emit one WARNING per error class per 5-min window; the rest are DEBUG.

    Otherwise a single network outage spams the production log with
    hundreds of identical lines, drowning real signal.
    """
    key = type(err).__name__
    now = time.time()
    last = _last_warned.get(key, 0.0)
    if now - last >= _RATE_LIMIT_S:
        _last_warned[key] = now
        logger.warning(f"YouTube stats fetch failed ({err})")
    else:
        logger.debug(f"YouTube stats fetch failed ({err}) [rate-limited]")


def _service():
    from core.youtube_publisher import youtube_publisher
    return youtube_publisher._get_service()


def fetch_stats(external_ids: list[str], force: bool = False) -> dict[str, dict]:
    """Return {external_id: {viewCount, likeCount, commentCount, ...}}.
    Best-effort; on failure returns whatever we have cached.
    """
    now = time.time()
    fresh, stale = {}, []
    for eid in external_ids:
        if not eid or eid.startswith("DRYRUN-"):
            continue
        c = _cache.get(eid)
        if c and not force and now - c["fetched_at"] < TTL_SECONDS:
            fresh[eid] = c["data"]
        else:
            stale.append(eid)

    if not stale:
        return fresh

    # Circuit breaker short-circuit: if YouTube has been failing repeatedly,
    # don't hammer it — return whatever we have cached and skip the API call
    # entirely until the cooldown elapses.
    if breaker.is_open(_BREAKER_KEY):
        for eid in stale:
            if eid in _cache:
                fresh[eid] = _cache[eid]["data"]
        logger.debug(
            f"youtube_stats: circuit open, served {len(fresh)}/{len(stale)} "
            f"from cache"
        )
        return fresh

    try:
        from core.net_resilience import with_retry
        svc = _service()
        # API allows up to 50 ids per call.
        for i in range(0, len(stale), 50):
            chunk = stale[i:i + 50]
            resp = with_retry(
                lambda: svc.videos().list(
                    part="statistics,snippet,contentDetails",
                    id=",".join(chunk),
                    maxResults=50,
                ).execute(),
                label="youtube_stats.list",
            )
            seen = set()
            for item in resp.get("items", []):
                eid = item["id"]
                seen.add(eid)
                stats = item.get("statistics", {}) or {}
                snip = item.get("snippet", {}) or {}
                data = {
                    "viewCount": int(stats.get("viewCount", 0) or 0),
                    "likeCount": int(stats.get("likeCount", 0) or 0),
                    "commentCount": int(stats.get("commentCount", 0) or 0),
                    "title": snip.get("title", ""),
                    "publishedAt": snip.get("publishedAt", ""),
                }
                _cache[eid] = {"data": data, "fetched_at": now}
                fresh[eid] = data
            for eid in chunk:
                if eid not in seen:
                    # cache empty so we don't hammer for missing/private ids
                    data = {"viewCount": 0, "likeCount": 0, "commentCount": 0,
                            "title": "", "publishedAt": ""}
                    _cache[eid] = {"data": data, "fetched_at": now}
                    fresh[eid] = data
        # Whole batch succeeded — reset the breaker so any open state clears.
        breaker.record_success(_BREAKER_KEY)
    except Exception as e:
        breaker.record_failure(_BREAKER_KEY)
        _log_failure(e)
        for eid in stale:
            if eid in _cache:
                fresh[eid] = _cache[eid]["data"]
    return fresh
