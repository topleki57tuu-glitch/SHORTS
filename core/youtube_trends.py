"""
Fetch trending YouTube Shorts via YouTube Data API v3.
Uses existing youtube_publisher auth (no extra setup).
"""

import re
from datetime import datetime, timedelta, timezone
from core.logger import logger
from core.youtube_publisher import youtube_publisher


def _parse_iso_duration(s: str) -> int:
    """PT1M30S -> 90 seconds. Returns 9999 on parse failure."""
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return 9999
    h, mi, sec = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + sec


def fetch_trending_shorts(
    region: str = "RU",
    max_results: int = 30,
    days: int = 7,
    query: str = "#shorts",
) -> list[dict]:
    """Top Shorts by views in last N days for given region."""
    service = youtube_publisher._get_service()
    published_after = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")

    # Try multiple queries until we get Cyrillic-titled results
    queries = [query] if region != "RU" else [
        "интересные факты shorts",
        "лайфхак shorts",
        "наука shorts",
        "shorts россия",
    ]
    ids = []
    for q in queries:
        try:
            search = service.search().list(
                part="id",
                q=q,
                type="video",
                videoDuration="short",
                regionCode=region,
                relevanceLanguage="ru" if region == "RU" else "en",
                order="viewCount",
                publishedAfter=published_after,
                maxResults=min(max_results, 50),
            ).execute()
            new_ids = [it["id"]["videoId"] for it in search.get("items", []) if it.get("id", {}).get("videoId")]
            ids += new_ids
            logger.info(f"YT search '{q}': {len(new_ids)} ids")
            if len(ids) >= max_results:
                break
        except Exception as e:
            logger.warning(f"YT search '{q}' failed: {e}")

    ids = list(dict.fromkeys(ids))[:max_results]
    if not ids:
        logger.warning("YT trends: no shorts found")
        return []

    videos = service.videos().list(
        part="snippet,contentDetails,statistics",
        id=",".join(ids),
        maxResults=50,
    ).execute()

    cyrillic_re = re.compile(r"[\u0400-\u04FF]")
    out = []
    for v in videos.get("items", []):
        dur = _parse_iso_duration(v.get("contentDetails", {}).get("duration", ""))
        if dur <= 0 or dur > 90:
            continue
        sn = v.get("snippet", {})
        title = sn.get("title", "").strip()
        # If region is RU, require Cyrillic in title or audio language ru
        if region == "RU":
            audio_lang = (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "")
            if not cyrillic_re.search(title) and not audio_lang.startswith("ru"):
                continue
        st = v.get("statistics", {})
        out.append({
            "title": title,
            "tags": sn.get("tags", []) or [],
            "channel": sn.get("channelTitle", ""),
            "views": int(st.get("viewCount", 0)),
            "likes": int(st.get("likeCount", 0)),
            "duration": dur,
            "video_id": v.get("id", ""),
        })

    out.sort(key=lambda x: x["views"], reverse=True)
    logger.info(f"YT trends: fetched {len(out)} shorts (top views: {out[0]['views'] if out else 0:,})")

    # Cache for downstream prompt examples
    global _LAST_TRENDS
    _LAST_TRENDS = out
    return out


_LAST_TRENDS: list[dict] = []


def get_examples(n: int = 5) -> list[dict]:
    """Return cached top trending shorts; lazily fetch if empty."""
    global _LAST_TRENDS
    if not _LAST_TRENDS:
        try:
            fetch_trending_shorts(region="RU", max_results=20, days=14)
        except Exception as e:
            logger.warning(f"YT trends lazy fetch failed: {e}")
    return _LAST_TRENDS[:n]
