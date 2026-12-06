"""
B-roll keyword performance tracking.

Records which scene-keywords were used per video (`record_scene_keywords`),
periodically aggregates retention from the `videos` table, and exposes
`top_keywords()` for biasing the LLM scene-keyword generator.

Storage: `data/broll_perf.yaml`:
    videos:
      "<video_id>":
        - "neural network"
        - "data scientist laptop"
        - "futuristic city"
    weights:                  # cached, refreshed periodically
      "neural network": 0.72
    detail:
      "neural network":
        retention_pct: 64.2
        videos: 4
"""
from __future__ import annotations

import threading
from collections import defaultdict
from pathlib import Path

import yaml

from core.db import db
from core.logger import logger
from core.models import Video


PERF_PATH = Path(__file__).resolve().parent.parent / "data" / "broll_perf.yaml"
MIN_SAMPLES = 2          # need at least N videos before a keyword is trusted
TOP_K = 12               # how many strong keywords to expose to the LLM
_lock = threading.Lock()


def _load() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}, "detail": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("videos", {})
        data.setdefault("weights", {})
        data.setdefault("detail", {})
        return data
    except Exception as e:
        logger.warning(f"broll_perf load failed ({e})")
        return {"videos": {}, "weights": {}, "detail": {}}


def _save(data: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def record_scene_keywords(video_id: int, keywords: list[str]) -> None:
    """Persist the scene keywords used for a given video.

    Called once per video, after the LLM produces per-scene keyword strings.
    Stored verbatim (lower-cased, whitespace-normalized) so the aggregator can
    later match equal strings across videos.
    """
    if not keywords:
        return
    cleaned = []
    for k in keywords:
        if not k:
            continue
        norm = " ".join(str(k).split()).strip().lower()
        if norm and norm not in cleaned:
            cleaned.append(norm)
    if not cleaned:
        return
    with _lock:
        data = _load()
        data["videos"][str(video_id)] = cleaned
        _save(data)


def refresh_weights() -> dict[str, float]:
    """Recompute average retention per keyword from the videos table.

    Reads `avg_view_pct` (0..100) populated by `analytics_persist`.
    A keyword's weight is its average retention across the videos that used it,
    normalized to 0..1 (100% retention -> 1.0). Keywords with < MIN_SAMPLES are
    excluded so noise doesn't dominate.
    """
    data = _load()
    by_video = data.get("videos") or {}
    if not by_video:
        return {}

    # Fetch retention per video from the persisted analytics in DB.
    with db.get_session() as session:
        rows = (
            session.query(Video.id, Video.avg_view_pct)
            .filter(Video.avg_view_pct.isnot(None))
            .all()
        )
    ret_map = {int(vid): float(ret or 0.0) for vid, ret in rows if (ret or 0.0) > 0}
    if not ret_map:
        return {}

    buckets: dict[str, list[float]] = defaultdict(list)
    for vid_str, kws in by_video.items():
        try:
            vid = int(vid_str)
        except (TypeError, ValueError):
            continue
        ret = ret_map.get(vid)
        if not ret:
            continue
        for kw in kws or []:
            buckets[kw].append(ret)

    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for kw, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg_ret = sum(samples) / len(samples)
        weights[kw] = round(min(1.0, max(0.0, avg_ret / 100.0)), 3)
        detail[kw] = {"retention_pct": round(avg_ret, 1), "videos": len(samples)}

    with _lock:
        data = _load()
        data["weights"] = weights
        data["detail"] = detail
        _save(data)
    logger.info(f"broll_perf weights refreshed: {len(weights)} keywords scored")
    return weights


def top_keywords(n: int = TOP_K) -> list[str]:
    """Return the top-N highest-scoring scene keywords (empty if not enough data)."""
    weights = _load().get("weights") or {}
    if not weights:
        return []
    ranked = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
    return [k for k, _ in ranked[:n]]
