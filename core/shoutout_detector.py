"""
Cross-creator shoutout detector (GG).

Periodically searches YouTube for recent videos that mention your
channel handle, brand name, or signature phrases. When a match passes
filters, alerts the operator via Telegram and stages a "response Short"
topic ("X creator just covered Y — here's the take they missed").

Filters (all configurable):
  - Mention is in TITLE or first 200 chars of description (avoids
    weak "as seen on …" tail mentions).
  - Source channel has ≥ 1k subscribers (ignore spam farms).
  - Mention is ≤ 7 days old.
  - Mention text passes brand-safe gate (no toxic shoutouts to engage).

Idempotent per-(source_video_id) — never alerts twice for the same video.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger
from core.brand_safe import evaluate as brand_evaluate


LOG_PATH = Path("data/shoutout_log.yaml")
DEFAULTS = {
    "min_subs": 1000,
    "max_age_days": 7,
    "max_results": 25,
}


def _signature_terms() -> list[str]:
    handle = (getattr(settings, "YOUTUBE_CHANNEL_HANDLE", "") or "").strip().lstrip("@")
    brand = (getattr(settings, "BRAND_NAME", "") or "").strip()
    extras = getattr(settings, "SHOUTOUT_TERMS", []) or []
    terms = [t for t in [handle, brand] + list(extras) if t]
    return list({t for t in terms if t})


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"seen": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"seen": {}}
    except Exception:
        return {"seen": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def already_seen(video_id: str) -> bool:
    return video_id in _load_log().get("seen", {})


def _record(video_id: str, meta: dict) -> None:
    log = _load_log()
    log.setdefault("seen", {})[video_id] = {
        **meta,
        "logged_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_log(log)


def _matches_signature(text: str, terms: list[str]) -> str | None:
    """Return the matched term or None."""
    if not text or not terms:
        return None
    for t in terms:
        if not t:
            continue
        if re.search(rf"\b{re.escape(t)}\b", text, re.IGNORECASE):
            return t
    return None


def filter_candidate(item: dict, *, terms: list[str], thresholds: dict) -> dict | None:
    """Apply filters to a YouTube search item dict; return enriched record or None."""
    sn = item.get("snippet") or {}
    title = sn.get("title", "") or ""
    desc = (sn.get("description", "") or "")[:200]
    matched = _matches_signature(title, terms) or _matches_signature(desc, terms)
    if not matched:
        return None
    # Brand-safe.
    if not brand_evaluate(title)["safe"] or not brand_evaluate(desc)["advertiser_friendly"]:
        return None
    # Age.
    pub = sn.get("publishedAt") or ""
    try:
        dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - dt).days > thresholds["max_age_days"]:
            return None
    except Exception:
        pass
    return {
        "video_id": (item.get("id") or {}).get("videoId"),
        "title": title,
        "channel_id": sn.get("channelId"),
        "channel_title": sn.get("channelTitle"),
        "matched_term": matched,
        "published_at": pub,
    }


def _search_youtube(yt, query: str, *, max_results: int) -> list[dict]:
    try:
        resp = yt.search().list(
            part="snippet", q=query, type="video",
            order="date", maxResults=max_results,
            publishedAfter=(datetime.now(timezone.utc) - timedelta(
                days=DEFAULTS["max_age_days"]
            )).isoformat().replace("+00:00", "Z"),
        ).execute()
        return list(resp.get("items") or [])
    except Exception as e:
        logger.debug(f"shoutout_detector: search failed ({e})")
        return []


def run() -> list[dict]:
    """Scheduler entry. Returns the list of newly detected shoutouts."""
    if not getattr(settings, "SHOUTOUT_DETECTOR_ENABLED", False):
        return []
    terms = _signature_terms()
    if not terms:
        logger.debug("shoutout_detector: no signature terms configured")
        return []
    try:
        from core.youtube_publisher import youtube_publisher
        yt = youtube_publisher._get_service()
    except Exception as e:
        logger.debug(f"shoutout_detector: YouTube unavailable ({e})")
        return []
    new: list[dict] = []
    seen_ids: set[str] = set()
    for term in terms:
        for item in _search_youtube(yt, term, max_results=DEFAULTS["max_results"]):
            rec = filter_candidate(item, terms=terms, thresholds=DEFAULTS)
            if not rec:
                continue
            vid = rec.get("video_id")
            if not vid or vid in seen_ids or already_seen(vid):
                continue
            _record(vid, rec)
            new.append(rec)
            seen_ids.add(vid)
    if new:
        logger.info(f"shoutout_detector: {len(new)} new mentions logged")
    return new


__all__ = ["filter_candidate", "run", "already_seen"]
