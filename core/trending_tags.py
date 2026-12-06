"""
Trending hashtag mining for YouTube Shorts.

Pulls top-performing Shorts from our existing `youtube_trends` module and
extracts the hashtags that appear in their titles + tag fields. Returns the
most frequent ones so the metadata generator can mix 2-3 currently-hot tags
into every upload — a strong algorithmic boost on Shorts (YT's system
clusters Shorts by trending hashtag co-occurrence).

Implementation notes:
  - Heavy file cache (default 6h TTL) keeps API quota usage low. Trending
    hashtags don't churn faster than that anyway.
  - Niche keywords from `settings.NICHE_KEYWORDS` bias the result: we only
    keep hashtags that co-occur with our niche to avoid drifting into
    irrelevant trends.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from config import settings
from core.logger import logger


CACHE_PATH = settings.PROJECT_ROOT / "data" / "trending_tags_cache.json"
CACHE_TTL_SEC = 6 * 3600
HASHTAG_RE = re.compile(r"#([\w\u0400-\u04FF][\w\u0400-\u04FF\-]{1,29})", re.UNICODE)

# Generic spammy tags we always strip — they show up everywhere and hurt SEO.
_BLOCKLIST = {
    "shorts", "short", "viral", "viralvideo", "fyp", "foryou", "foryoupage",
    "trending", "trend", "tiktok", "reels", "subscribe", "like", "follow",
    "video", "youtube", "youtubeshorts", "新", "explore",
}


def _load_cache() -> dict:
    try:
        if CACHE_PATH.exists():
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug(f"trending_tags: cache read failed ({e})")
    return {}


def _save_cache(data: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.debug(f"trending_tags: cache save failed ({e})")


def _extract_from_text(text: str) -> list[str]:
    return [m.lower() for m in HASHTAG_RE.findall(text or "")]


def _niche_keywords() -> list[str]:
    raw = (getattr(settings, "NICHE_KEYWORDS", "") or "").strip().lower()
    return [k.strip() for k in raw.split(",") if k.strip()] if raw else []


def mine_trending_tags(top_n: int = 5, *, force_refresh: bool = False) -> list[str]:
    """Return up to `top_n` trending hashtags as `#tag` strings.

    Cached in `data/trending_tags_cache.json` for `CACHE_TTL_SEC`.
    """
    cache = _load_cache()
    now = time.time()
    if not force_refresh:
        ts = float(cache.get("fetched_at", 0) or 0)
        tags = cache.get("tags") or []
        if tags and (now - ts) < CACHE_TTL_SEC:
            return ["#" + t for t in tags[:top_n]]

    # Fetch fresh.
    try:
        from core.youtube_trends import fetch_trending_shorts
        region = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").upper()
        if region == "RU":
            region_code = "RU"
        elif region == "EN":
            region_code = "US"
        else:
            region_code = "US"
        videos = fetch_trending_shorts(region=region_code, max_results=30, days=7) or []
    except Exception as e:
        logger.warning(f"trending_tags: fetch_trending_shorts failed: {e}")
        videos = []

    counts: dict[str, int] = {}
    for v in videos:
        # Hashtags from the title (creators put them there a lot on Shorts).
        for tag in _extract_from_text(v.get("title", "")):
            counts[tag] = counts.get(tag, 0) + 1
        # Plus the actual YT `tags` field (these don't have # prefix).
        for tag in (v.get("tags") or []):
            t = re.sub(r"\s+", "", str(tag)).lower()
            if t:
                counts[t] = counts.get(t, 0) + 1

    # Strip blocklist + too-short tags.
    counts = {k: v for k, v in counts.items()
              if k not in _BLOCKLIST and 2 <= len(k) <= 30}

    # Niche bias: if niche keywords are set, only keep tags whose name contains
    # any niche keyword OR appear in at least 2 different niche videos.
    niche = _niche_keywords()
    if niche:
        niched: dict[str, int] = {}
        for k, c in counts.items():
            if any(nk in k for nk in niche):
                niched[k] = c + 2  # bonus weight for direct niche hits
            elif c >= 2:
                niched[k] = c
        counts = niched or counts

    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    top_tags = [k for k, _ in ranked[:max(top_n * 3, 12)]]  # store a few extras for variation

    _save_cache({"fetched_at": now, "tags": top_tags})
    logger.info(f"trending_tags: mined {len(top_tags)} tags (top: {top_tags[:5]})")
    return ["#" + t for t in top_tags[:top_n]]
