"""
Fetch our channel's current top-performing video for the end-card loop.

Showing a small "watch next" thumbnail+title card in the closing seconds of
every Short keeps viewers inside the channel ecosystem (boosts session
duration — a metric YouTube weighs heavily). YT's Shorts feed doesn't expose
end-screen cards the way long-form does, so we burn it into the video itself.

Caches the lookup for 12h to avoid spending API quota on every render.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

from config import settings
from core.logger import logger


CACHE_PATH = settings.PROJECT_ROOT / "data" / "channel_top_cache.json"
THUMBS_DIR = settings.PROJECT_ROOT / "data" / "channel_thumbs"
CACHE_TTL_SEC = 12 * 3600


def _load_cache() -> dict:
    try:
        if CACHE_PATH.exists():
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug(f"channel_top: cache read failed ({e})")
    return {}


def _save_cache(data: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.debug(f"channel_top: cache save failed ({e})")


def _download_thumb(url: str, video_id: str) -> str | None:
    try:
        THUMBS_DIR.mkdir(parents=True, exist_ok=True)
        out = THUMBS_DIR / f"{video_id}.jpg"
        if out.exists() and out.stat().st_size > 1000:
            return str(out)
        r = requests.get(url, timeout=15)
        if r.status_code == 200 and r.content:
            out.write_bytes(r.content)
            return str(out)
    except Exception as e:
        logger.debug(f"channel_top: thumb download failed ({e})")
    return None


def get_top_video(
    *,
    exclude_video_id: str | None = None,
    force_refresh: bool = False,
) -> dict | None:
    """Return {'video_id','title','thumbnail_path','views'} for the top video,
    or None if unavailable. `exclude_video_id` skips the currently-publishing
    video so we never recommend a Short back to itself.
    """
    cache = _load_cache()
    now = time.time()
    fresh = (not force_refresh) and (now - float(cache.get("fetched_at", 0) or 0)) < CACHE_TTL_SEC
    if fresh and cache.get("candidates"):
        for c in cache["candidates"]:
            if c.get("video_id") and c["video_id"] != exclude_video_id:
                return c
        return None

    try:
        from core.youtube_publisher import youtube_publisher
        service = youtube_publisher._get_service()
        # Top 5 of OUR videos by views.
        resp = service.search().list(
            part="id",
            forMine=True,
            type="video",
            order="viewCount",
            maxResults=5,
        ).execute()
        ids = [it["id"]["videoId"] for it in resp.get("items", []) if it.get("id", {}).get("videoId")]
        if not ids:
            logger.info("channel_top: no videos on channel yet")
            _save_cache({"fetched_at": now, "candidates": []})
            return None

        details = service.videos().list(
            part="snippet,statistics",
            id=",".join(ids),
        ).execute()

        candidates: list[dict] = []
        for v in details.get("items", []):
            sn = v.get("snippet", {}) or {}
            st = v.get("statistics", {}) or {}
            thumbs = sn.get("thumbnails", {}) or {}
            # Prefer high-res, fall back gracefully.
            thumb_url = (
                (thumbs.get("maxres") or thumbs.get("high") or
                 thumbs.get("medium") or thumbs.get("default") or {})
                .get("url")
            )
            vid = v.get("id", "")
            thumb_path = _download_thumb(thumb_url, vid) if thumb_url else None
            candidates.append({
                "video_id": vid,
                "title": sn.get("title", ""),
                "thumbnail_path": thumb_path,
                "views": int(st.get("viewCount", 0) or 0),
            })

        candidates.sort(key=lambda c: c["views"], reverse=True)
        _save_cache({"fetched_at": now, "candidates": candidates})
        logger.info(f"channel_top: refreshed; top={candidates[0]['views']:,} views" if candidates else "channel_top: empty")

        for c in candidates:
            if c.get("thumbnail_path") and c["video_id"] != exclude_video_id:
                return c
    except Exception as e:
        logger.warning(f"channel_top: refresh failed ({e})")

    return None
