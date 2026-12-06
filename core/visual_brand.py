"""
Visual brand lock (DH).

Reads `data/visual_brand.yaml` and exposes constants that **must never
be overridden by bandits**. Any module that supports brand-locking
should call `accent_color()`, `stroke_color()`, `locked_*()` and respect
non-None values. Returning None = "bandit free".

Cross-video consistency on these axes builds parasocial recognition,
which lifts day-2+ retention more than any single edit.
"""
from __future__ import annotations

import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "data" / "visual_brand.yaml"
_lock = threading.Lock()
_cache: dict | None = None


_DEFAULTS = {
    "accent_color": [255, 232, 0, 255],
    "stroke_color": [0, 0, 0, 255],
    "default_music_genre": None,
    "locked_visual_hook": None,
    "locked_ken_burns": None,
}


def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    with _lock:
        if _cache is not None:
            return _cache
        if not CONFIG_PATH.exists():
            _cache = dict(_DEFAULTS)
            return _cache
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            merged = dict(_DEFAULTS)
            merged.update({k: v for k, v in data.items() if k in _DEFAULTS})
            _cache = merged
        except Exception as e:
            logger.warning(f"visual_brand: load failed ({e}); using defaults")
            _cache = dict(_DEFAULTS)
        return _cache


def reload() -> dict:
    """Drop the cache and re-read the file. Useful after manual edits."""
    global _cache
    with _lock:
        _cache = None
    return _load()


def _as_color_tuple(val, default):
    if val is None:
        return tuple(default)
    try:
        t = tuple(int(x) for x in val)
        if len(t) == 3:
            t = t + (255,)
        if len(t) == 4 and all(0 <= c <= 255 for c in t):
            return t
    except Exception:
        pass
    return tuple(default)


def accent_color() -> tuple[int, int, int, int]:
    """Locked accent RGBA tuple for active subtitle word / emphasis."""
    return _as_color_tuple(_load().get("accent_color"),
                            _DEFAULTS["accent_color"])


def stroke_color() -> tuple[int, int, int, int]:
    """Locked stroke RGBA tuple for ALL caption outlines."""
    return _as_color_tuple(_load().get("stroke_color"),
                            _DEFAULTS["stroke_color"])


def default_music_genre() -> str | None:
    v = _load().get("default_music_genre")
    return str(v) if isinstance(v, str) and v.strip() else None


def locked_visual_hook() -> str | None:
    v = _load().get("locked_visual_hook")
    return str(v) if isinstance(v, str) and v.strip() else None


def locked_ken_burns() -> str | None:
    v = _load().get("locked_ken_burns")
    return str(v) if isinstance(v, str) and v.strip() else None


def is_brand_locked(field: str) -> bool:
    """Convenience: True iff `field` has a non-None lock value."""
    if field == "visual_hook":
        return locked_visual_hook() is not None
    if field == "ken_burns":
        return locked_ken_burns() is not None
    if field == "music_genre":
        return default_music_genre() is not None
    return False
