"""
Trending sound tracker (CD).

YouTube does not publicly expose Shorts trending audio. We approach this
in two layers:

  1. **Curated list** (`data/trending_sounds.yaml`) — owner manually tags
     a handful of `assets/music/*.mp3` filenames as "trending" with an
     expiry date. The boost is meaningful (×1.3) but capped.
  2. **Scraper stub** — `refresh_from_remote()` is a placeholder that
     can be wired to scrape a public Shorts-trending source later (e.g.
     a TikTok mirror). Until wired, it's a no-op.

Boost is applied multiplicatively to `music_perf.weight_for()` results
so it stacks with the retention bandit without overriding it.
"""
from __future__ import annotations

import threading
from datetime import date, datetime
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "data" / "trending_sounds.yaml"
BOOST_MULTIPLIER = 1.3   # +30% weight when a track is currently trending
_lock = threading.Lock()


_DEFAULTS = {
    # owner can add: "track_filename.mp3": "YYYY-MM-DD" (expiry, inclusive)
    "trending": {},
    "last_refresh": None,
}


def _ensure_default() -> None:
    if CONFIG_PATH.exists():
        return
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(_DEFAULTS, f, allow_unicode=True, sort_keys=False)


def _load() -> dict:
    _ensure_default()
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("trending", {})
        return d
    except Exception as e:
        logger.warning(f"trending_sounds: load failed ({e})")
        return dict(_DEFAULTS)


def _save(d: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def _is_active(expiry: str | None) -> bool:
    if not expiry:
        return True
    try:
        exp = datetime.fromisoformat(str(expiry)).date()
    except (ValueError, TypeError):
        return False
    return exp >= date.today()


def is_trending(track_name: str) -> bool:
    """Return True if the given (basename) is currently flagged trending."""
    if not track_name:
        return False
    name = Path(track_name).name
    table = _load().get("trending") or {}
    if name not in table:
        return False
    return _is_active(table[name])


def boost_for(track_name: str) -> float:
    """Return multiplier (1.0 if not trending, BOOST_MULTIPLIER if it is)."""
    return BOOST_MULTIPLIER if is_trending(track_name) else 1.0


def mark_trending(track_name: str, expiry: str) -> None:
    """Programmatic / CLI helper to flag a track."""
    name = Path(track_name).name
    with _lock:
        d = _load()
        d["trending"][name] = str(expiry)
        _save(d)
    logger.info(f"trending_sounds: marked '{name}' trending until {expiry}")


def expire_stale() -> int:
    """Remove entries whose expiry has passed. Returns count removed."""
    with _lock:
        d = _load()
        table = d.get("trending") or {}
        removed = [k for k, v in table.items() if not _is_active(v)]
        for k in removed:
            table.pop(k, None)
        d["trending"] = table
        d["last_refresh"] = datetime.utcnow().isoformat()
        _save(d)
    if removed:
        logger.info(f"trending_sounds: expired {len(removed)} entries: {removed}")
    return len(removed)


def refresh_from_remote() -> int:
    """Stub: scrape an external trending-audio source. Currently a no-op.

    Hook future implementation (e.g. Pixabay trending RSS, TikTok mirror)
    here. Returns count of new entries added.
    """
    expire_stale()
    return 0
