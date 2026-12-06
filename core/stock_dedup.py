"""
Track recently-used stock-video clip IDs so we don't repeat the same B-roll
across multiple Shorts. Backed by a tiny JSON file (no DB migration needed).

Usage:
    from core.stock_dedup import was_used_recently, mark_used
    if was_used_recently("pexels", clip_id):
        continue   # try the next candidate
    ...
    mark_used("pexels", clip_id)
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from config import settings
from core.logger import logger

_STORE_PATH = settings.PROJECT_ROOT / "output" / "stock_used.json"
_LOCK = threading.Lock()
# How long a clip is considered "recently used" and should be skipped.
_TTL_SECONDS = 60 * 24 * 3600  # 60 days


def _load() -> dict:
    if not _STORE_PATH.exists():
        return {}
    try:
        return json.loads(_STORE_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"stock_dedup: failed to read {_STORE_PATH.name} ({e}); resetting")
        return {}


def _save(data: dict) -> None:
    _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STORE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    tmp.replace(_STORE_PATH)


def _gc(data: dict) -> dict:
    cutoff = time.time() - _TTL_SECONDS
    return {
        provider: {cid: ts for cid, ts in items.items() if ts >= cutoff}
        for provider, items in data.items()
    }


def was_used_recently(provider: str, clip_id) -> bool:
    """Return True if this clip_id has been used in the last 60 days."""
    if clip_id is None:
        return False
    key = str(clip_id)
    with _LOCK:
        data = _load()
        items = data.get(provider, {})
        ts = items.get(key)
        if ts is None:
            return False
        return (time.time() - ts) < _TTL_SECONDS


def mark_used(provider: str, clip_id) -> None:
    """Record this clip_id as used at the current time."""
    if clip_id is None:
        return
    key = str(clip_id)
    with _LOCK:
        data = _load()
        data = _gc(data)
        items = data.setdefault(provider, {})
        items[key] = time.time()
        _save(data)


def try_claim(provider: str, candidate_ids: list, *, shuffle: bool = True):
    """Atomically pick the first un-used candidate and mark it as used.

    Replaces the racy ``was_used_recently → random.choice → mark_used``
    pattern: with 7 parallel B-roll fetches in flight, two threads
    could both observe the same top clip as "fresh" before either
    persisted ``mark_used`` — and we'd ship two scenes with the same
    footage. ``try_claim`` does the check + write under a single lock
    acquisition so the claim is atomic across threads.

    Returns the claimed ``clip_id`` (string representation match-safe)
    or ``None`` if every candidate is already marked recently used.
    """
    if not candidate_ids:
        return None
    ids = [c for c in candidate_ids if c is not None]
    if not ids:
        return None
    if shuffle:
        import random as _r
        ids = list(ids)
        _r.shuffle(ids)
    cutoff = time.time() - _TTL_SECONDS
    with _LOCK:
        data = _load()
        data = _gc(data)
        items = data.setdefault(provider, {})
        for cid in ids:
            key = str(cid)
            ts = items.get(key, 0)
            if ts < cutoff:
                items[key] = time.time()
                _save(data)
                return cid
    return None
