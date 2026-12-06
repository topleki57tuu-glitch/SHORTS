"""
Trend nowcasting (IA).

Combines three momentum signals to forecast a topic's 24–72h trajectory:

  - **Search velocity**: derivative of Google-Trends-style interest
    (pulled via existing `trends_source.fetch_interest`, falls back to
    the channel's own search-impressions if available).
  - **Social velocity**: rate-of-change of mention counts from
    `news_source.fresh_items()` (proxy for Twitter/X/Reddit chatter).
  - **Vertical momentum**: per-niche `topic_performance` rolling slope
    over last 14d.

The forecast is a single score `momentum` in [-1, +1]:
  - `> +0.4`  : "rising" — push to top of Topic queue.
  - `-0.2..+0.4`: "stable" — normal scoring.
  - `< -0.2`  : "fading" — deprioritise.

Persists snapshot to `data/trend_nowcast.yaml` so other modules
(content_gap, view_predictor) can read without recomputing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/trend_nowcast.yaml")
DEFAULTS = {
    "search_weight": 0.45,
    "social_weight": 0.30,
    "vertical_weight": 0.25,
    "horizon_hours": 48,
}


def _slope(series: list[float]) -> float:
    """Normalised slope of a short series; returns value in approx [-1, +1]."""
    if len(series) < 2:
        return 0.0
    n = len(series)
    xs = list(range(n))
    mx = (n - 1) / 2.0
    my = sum(series) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, series))
    den = sum((x - mx) ** 2 for x in xs)
    if den < 1e-9:
        return 0.0
    slope = num / den
    # Normalise against the mean magnitude so |slope| is comparable across topics.
    scale = max(1e-6, abs(my))
    return max(-1.0, min(1.0, slope / scale))


def _search_velocity(topic: str) -> float:
    try:
        from core import trends_source
        if hasattr(trends_source, "fetch_interest"):
            series = trends_source.fetch_interest(topic) or []
            if isinstance(series, list) and series:
                return _slope([float(x) for x in series[-7:]])
    except Exception as e:
        logger.debug(f"trend_nowcast: search velocity unavailable ({e})")
    return 0.0


def _social_velocity(topic: str) -> float:
    try:
        from core import news_source
        items = news_source.fresh_items(query=topic, days=7) or []
    except Exception as e:
        logger.debug(f"trend_nowcast: news_source unavailable ({e})")
        return 0.0
    if not items:
        return 0.0
    # Bucket items into 7 daily buckets.
    now = datetime.now(timezone.utc)
    buckets = [0] * 7
    for it in items:
        ts = it.get("published_at") or it.get("ts")
        if not ts:
            continue
        try:
            dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except Exception:
            continue
        age_d = int((now - (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt)).days)
        if 0 <= age_d < 7:
            buckets[6 - age_d] += 1
    return _slope([float(x) for x in buckets])


def _vertical_momentum(niche: str | None) -> float:
    if not niche:
        return 0.0
    try:
        from core import topic_performance
        if hasattr(topic_performance, "format_trend"):
            return float(topic_performance.format_trend(niche) or 0.0)
    except Exception:
        pass
    return 0.0


def score(topic: str, *, niche: str | None = None) -> dict:
    """Compute the momentum score + components."""
    w = DEFAULTS
    sv = _search_velocity(topic)
    so = _social_velocity(topic)
    vm = _vertical_momentum(niche)
    momentum = (
        w["search_weight"] * sv
        + w["social_weight"] * so
        + w["vertical_weight"] * vm
    )
    band = "stable"
    if momentum >= 0.4:
        band = "rising"
    elif momentum <= -0.2:
        band = "fading"
    return {
        "topic": topic,
        "niche": niche,
        "momentum": round(momentum, 4),
        "band": band,
        "components": {
            "search": round(sv, 4),
            "social": round(so, 4),
            "vertical": round(vm, 4),
        },
    }


def snapshot(topics: list[str]) -> list[dict]:
    """Score a batch of topics & persist to disk."""
    out = [score(t) for t in topics]
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "scores": out,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    rising = [s for s in out if s["band"] == "rising"]
    if rising:
        logger.info(f"trend_nowcast: {len(rising)} rising topics")
    return out


def load() -> dict:
    if not LOG_PATH.exists():
        return {"scores": []}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"scores": []}
    except Exception:
        return {"scores": []}


__all__ = ["score", "snapshot", "load"]
