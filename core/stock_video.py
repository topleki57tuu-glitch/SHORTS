"""
Unified stock video fetcher: Pexels + Pixabay with circuit breakers and
local-cache fallback.

Order of operations for each call:
  1. For every provider whose breaker is closed, try in random order.
  2. Each failure trips the per-provider breaker (3 fails in 10min => 30min ban).
  3. If every provider is down/banned, fall back to a random previously-cached
     stock clip — far better than producing a static-only video that will be
     rejected by the quality gate downstream.

This was added after observing video_31 in production: all providers returned
403 simultaneously, the render proceeded with zero scenes, and the broken
output landed on YouTube. The cache-fallback closes that hole — the video
won't be perfectly thematic but it WILL have moving B-roll, which is the
table-stakes requirement that quality_gate enforces (frame-variance check).
"""

import random
import shutil
from pathlib import Path

import yaml

from config import settings
from core.circuit_breaker import breaker
from core.logger import logger
from core.pexels_service import pexels_service
from core.pixabay_service import pixabay_service


_CACHE_DIRS = ("output/pexels", "output/pixabay")
_MANIFEST_PATH = Path("output/_stock_manifest.yaml")
# Drop the cache-fallback rather than insert a wildly off-topic clip.
# Coffee-farmer-in-Git-video class of bug: better to lose a scene than
# to confuse the viewer (kills retention harder than a missing scene).
# Lowered from 0.20 → 0.05 while Pexels CDN is Cloudflare-blocked: all
# cached clips are tech-themed anyway, so even a low-similarity match
# is better than a solid-colour scene that trips quality_guard.
_FALLBACK_MIN_SIMILARITY = float(
    getattr(settings, "STOCK_FALLBACK_MIN_SIMILARITY", 0.05)
)


def _load_manifest() -> dict:
    if not _MANIFEST_PATH.exists():
        return {}
    try:
        return yaml.safe_load(_MANIFEST_PATH.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _save_manifest(d: dict) -> None:
    _MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        _MANIFEST_PATH.write_text(
            yaml.safe_dump(d, allow_unicode=True), encoding="utf-8",
        )
    except Exception as e:
        logger.debug(f"stock_video: manifest save failed ({e})")


def _record_fetch(filename: str, query: str) -> None:
    """Remember which query produced which cached clip — enables relevance-ranked fallback."""
    if not filename or not query:
        return
    m = _load_manifest()
    m[Path(filename).name] = (query or "").strip()[:200]
    _save_manifest(m)


def _rank_cached_by_query(query: str, candidates: list[Path]) -> list[tuple[Path, float]]:
    """Return [(path, similarity)] sorted descending by relevance to `query`.

    Uses char-trigram TF-IDF cosine against the filename's recorded query
    in the manifest. Files with no manifest entry get similarity 0 — they
    are kept as last-resort options but will not be chosen if any tagged
    clip clears the minimum threshold.
    """
    if not candidates:
        return []
    try:
        from core.text_vec import vectorise, cosine
    except Exception:
        # text_vec unavailable — degrade to legacy random behaviour.
        random.shuffle(candidates)
        return [(p, 0.0) for p in candidates]
    manifest = _load_manifest()
    qv = vectorise(query or "")
    scored: list[tuple[Path, float]] = []
    for p in candidates:
        past_q = manifest.get(p.name, "")
        sim = cosine(qv, vectorise(past_q)) if past_q else 0.0
        scored.append((p, sim))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def _local_cache_fallback(
    video_id: int, suffix: str, *, query: str = "",
) -> str | None:
    """Copy the cached clip MOST SEMANTICALLY SIMILAR to `query`.

    Falls back to None (caller must handle) if no cached clip clears the
    minimum similarity bar — this is intentional: serving a coffee-farmer
    clip for a Git-commands video kills retention worse than the scene
    being a solid colour.
    """
    candidates: list[Path] = []
    for sub in _CACHE_DIRS:
        d = settings.PROJECT_ROOT / sub
        if d.exists():
            candidates.extend(d.glob("*.mp4"))
    if not candidates:
        return None
    ranked = _rank_cached_by_query(query, candidates)
    top, top_sim = ranked[0]
    if query and top_sim < _FALLBACK_MIN_SIMILARITY:
        logger.warning(
            f"stock_video: cache fallback refused — best similarity "
            f"{top_sim:.2f} < {_FALLBACK_MIN_SIMILARITY} for query "
            f"{query!r}. Caller will get a solid-colour scene instead."
        )
        return None
    dst = settings.PROJECT_ROOT / "output" / "pexels" / f"pexels_{video_id}{suffix}.mp4"
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(top, dst)
        logger.warning(
            f"stock_video: all providers down — reused cached clip "
            f"{top.name} (sim={top_sim:.2f} vs {query!r}) for video_{video_id}{suffix}"
        )
        return str(dst)
    except Exception as e:
        logger.error(f"stock_video: cache fallback copy failed: {e}")
        return None


def fetch_background(query: str, video_id: int, suffix: str = "") -> str:
    """Try sources in random order with circuit breakers; cache-fallback if all fail."""
    sources = []
    if settings.PEXELS_API_KEY:
        sources.append(("pexels", pexels_service.fetch))
    if settings.PIXABAY_API_KEY:
        sources.append(("pixabay", pixabay_service.fetch))
    if not sources:
        # Even with no API keys, the cache fallback is better than nothing.
        out = _local_cache_fallback(video_id, suffix, query=query)
        if out:
            return out
        raise RuntimeError("No stock video providers configured and no cache available")

    random.shuffle(sources)
    last_err = None
    skipped_open = []
    for name, fn in sources:
        if breaker.is_open(name):
            skipped_open.append(name)
            continue
        try:
            result = fn(query, video_id, suffix)
            breaker.record_success(name)
            # Record query→file mapping so future cache-fallback can rank
            # by relevance instead of picking a random unrelated clip.
            try:
                _record_fetch(result, query)
            except Exception as e:
                logger.debug(f"stock_video: manifest record failed ({e})")
            return result
        except Exception as e:
            breaker.record_failure(name)
            logger.warning(f"{name} failed: {e}")
            last_err = e

    # All live providers failed (or all are circuit-open) -> use local cache.
    out = _local_cache_fallback(video_id, suffix, query=query)
    if out:
        return out

    # Truly nothing we can do — let the upstream catch raise the alarm.
    if skipped_open:
        raise RuntimeError(
            f"All stock providers failed/banned (open={skipped_open}); "
            f"last error: {last_err}"
        )
    raise RuntimeError(f"All stock providers failed; last error: {last_err}")
