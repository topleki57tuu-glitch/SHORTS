"""
Trending audio signal for YouTube Shorts background-music selection.

YouTube's Shorts algorithm meaningfully boosts videos whose audio overlaps
with currently-trending sounds. The public YT Data API does NOT expose
"Shorts trending sounds" directly, but the `videos.list?chart=mostPopular`
endpoint with the Music category gives us a steady proxy: titles of
currently popular music videos in our target region. We don't (and legally
can't) re-use those clips, but we DO use their titles as a *mood / genre
ranking signal* over our existing local music library (`assets/music/`).

If our local file is named e.g. `Synthwave_pulse_03.mp3` and several
trending music titles tonight contain "synthwave" / "phonk" / "pulse",
that track gets a multiplicative boost in `core/music_mood.py`'s weighted
random pick.

Cached to `data/trending_audio.yaml` with a 12h TTL. Refresh is opt-in
(scheduler calls `refresh_if_stale`); failures are fully silent so the
pipeline never blocks on this.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = _ROOT / "data" / "trending_audio.yaml"

DEFAULT_TTL_SECONDS = 12 * 3600  # refresh twice a day
DEFAULT_REGION = "RU"
MUSIC_CATEGORY_ID = "10"
MAX_RESULTS = 50

# Genre/mood keywords we look for in trending titles + map to our local
# filename genre buckets. Order matters only for tie-breaking.
GENRE_KEYWORDS: dict[str, list[str]] = {
    "synthwave":  ["synthwave", "synth", "phonk", "drift", "retro", "neon", "cyber", "pulse"],
    "cinematic":  ["epic", "trailer", "cinematic", "battle", "dramatic", "score"],
    "lofi":       ["lofi", "lo-fi", "chillhop", "chill beats", "study beats", "relax"],
    "corporate":  ["corporate", "uplift", "motivational", "inspire", "background"],
    "ambient":    ["ambient", "calm", "meditation", "atmos", "deep"],
    # Common-in-Russia popular sub-genres that map to our nearest local bucket.
    "synthwave_ru": ["фонк", "phonk", "драйв", "ритм"],   # → synthwave
}

# Resolve cross-bucket aliases to the canonical genre we actually have files in.
ALIAS_TO_CANON = {
    "synthwave_ru": "synthwave",
}


# --------------- cache helpers ---------------

def _load_cache() -> dict:
    if not CACHE_PATH.exists():
        return {}
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def _save_cache(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _cache_fresh(data: dict, ttl: int = DEFAULT_TTL_SECONDS) -> bool:
    ts = int(data.get("fetched_at", 0))
    return (time.time() - ts) < ttl


# --------------- fetch + parse ---------------

def _fetch_titles(region: str = DEFAULT_REGION, limit: int = MAX_RESULTS) -> list[str]:
    """Pull current Most Popular Music titles for region. Quota: 1 unit."""
    from core.youtube_publisher import youtube_publisher
    service = youtube_publisher._get_service()
    resp = service.videos().list(
        part="snippet",
        chart="mostPopular",
        regionCode=region,
        videoCategoryId=MUSIC_CATEGORY_ID,
        maxResults=min(limit, 50),
    ).execute()
    titles = []
    for item in resp.get("items", []):
        t = (item.get("snippet") or {}).get("title")
        if t:
            titles.append(t)
    return titles


def extract_genre_signals(titles: list[str]) -> dict[str, int]:
    """Count how often each canonical genre's keywords appear across titles.

    Multi-word/Cyrillic keywords are handled via case-insensitive substring
    search (boundary regex doesn't play well with Cyrillic word chars in py
    `re` without UNICODE flag — substring is fine here since trending titles
    are short).
    """
    counts: dict[str, int] = {}
    for raw in titles:
        t = raw.lower()
        # Dedupe by canonical genre WITHIN a title — otherwise an alias
        # bucket (e.g. "synthwave_ru") and the canonical "synthwave" bucket
        # could both fire on the same title and double-count.
        hit_canons: set[str] = set()
        for genre, kws in GENRE_KEYWORDS.items():
            canon = ALIAS_TO_CANON.get(genre, genre)
            if canon in hit_canons:
                continue
            for kw in kws:
                if kw in t:
                    hit_canons.add(canon)
                    break
        for c in hit_canons:
            counts[c] = counts.get(c, 0) + 1
    return counts


def refresh(region: str | None = None, force: bool = False) -> dict:
    """Refresh the trending-audio cache and return the new snapshot.

    Returns the cached dict on any error or when stale-fresh + not forced.
    """
    region = region or getattr(settings, "TRENDING_AUDIO_REGION", DEFAULT_REGION)
    cur = _load_cache()
    if not force and _cache_fresh(cur):
        return cur
    try:
        titles = _fetch_titles(region=region)
    except Exception as e:
        logger.warning(f"trending_audio: fetch failed ({e}); keeping previous cache")
        return cur
    signals = extract_genre_signals(titles)
    snap = {
        "fetched_at": int(time.time()),
        "region": region,
        "titles": titles[:50],
        "signals": signals,
    }
    _save_cache(snap)
    logger.info(f"trending_audio: refreshed ({len(titles)} titles, signals={signals})")
    return snap


def refresh_if_stale() -> dict:
    cur = _load_cache()
    if _cache_fresh(cur):
        return cur
    return refresh()


# --------------- consumer API ---------------

def current_signals() -> dict[str, int]:
    """Return the latest cached genre-signal counts. Empty if never fetched."""
    return dict(_load_cache().get("signals", {}) or {})


def boost_for_genre(genre: str, base: float = 1.0, max_boost: float = 1.8) -> float:
    """Multiplicative weight boost for a genre based on trending overlap.

    Linear scale: each trending hit adds ~5% up to `max_boost`. No hits => 1.0.
    Disabled if `TRENDING_AUDIO_ENABLED` is False.
    """
    if not getattr(settings, "TRENDING_AUDIO_ENABLED", True):
        return base
    if not genre:
        return base
    sigs = current_signals()
    hits = int(sigs.get(genre, 0))
    if hits <= 0:
        return base
    boost = min(max_boost, base + 0.05 * hits)
    return boost


def boost_for_filename(name: str) -> float:
    """Convenience: detect genre from filename then return its trending boost."""
    from core.music_genres import genre_of
    genre = genre_of(name)
    if genre:
        return boost_for_genre(genre)
    return 1.0

