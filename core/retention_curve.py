"""
Retention-curve auto-fix.

Pulls per-second audience watch ratio from YouTube Analytics for recently
published videos, identifies the timestamps where viewers consistently bail,
and feeds those "danger zones" into the script generator as system-prompt
constraints. The script LLM then knows that — for *this* channel — most
videos lose 25%+ of viewers around second 8-12 and is told to plant a
cliffhanger or sharp angle there.

Why per-second matters
----------------------
`avg_view_pct` is a single scalar; it tells you something is wrong but not
WHERE. The `audienceWatchRatio` metric with `dimensions=elapsedVideoTimeRatio`
returns a 100-bucket curve (0..1 elapsed → fraction still watching). One
uphill slope between buckets = a re-watch loop; a steep drop = the hook
fizzled / payoff hadn't landed yet.

Cache + rate limits
-------------------
Curves rarely change for a video older than 24h, so we cache aggressively in
`data/retention_curves.yaml`. The aggregate "danger zones" snapshot is also
cached so script generation doesn't pay a YT-Analytics roundtrip per video.
"""
from __future__ import annotations

import time
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = _ROOT / "data" / "retention_curves.yaml"

DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_TOP_N = 10                      # how many recent videos to aggregate
DROP_THRESHOLD = 0.20                   # 20% drop between adjacent buckets = danger
MIN_VIEWS_FOR_CURVE = 100               # below this, retention curve is too noisy
DANGERZONE_TTL_SECONDS = 6 * 3600       # refresh aggregated zones 4x/day max


# --------------- cache ---------------

def _load_cache() -> dict:
    if not CACHE_PATH.exists():
        return {"curves": {}, "zones": {}, "fetched_at": 0}
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("curves", {})
        d.setdefault("zones", {})
        d.setdefault("fetched_at", 0)
        return d
    except Exception:
        return {"curves": {}, "zones": {}, "fetched_at": 0}


def _save_cache(d: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# --------------- API fetch ---------------

def fetch_curve(external_id: str, days: int = DEFAULT_LOOKBACK_DAYS,
                force: bool = False) -> list[float] | None:
    """Return a 100-bucket watch-ratio array for one video, or None if
    unavailable. Buckets are in elapsed-time order (0..99 → 0..1.0 ratio).
    """
    cache = _load_cache()
    rec = (cache.get("curves") or {}).get(external_id)
    now = time.time()
    if rec and not force and (now - int(rec.get("fetched_at", 0))) < 24 * 3600:
        return list(rec.get("buckets") or []) or None

    # Late import — analytics is optional + heavy.
    try:
        from core.youtube_analytics import _service, _has_analytics_scope
    except Exception as e:
        logger.debug(f"retention_curve: analytics module unavailable ({e})")
        return None
    if not _has_analytics_scope():
        return None

    from datetime import date, timedelta
    end = date.today()
    start = end - timedelta(days=max(1, days))
    try:
        svc = _service()
        resp = svc.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="audienceWatchRatio",
            dimensions="elapsedVideoTimeRatio",
            filters=f"video=={external_id}",
            maxResults=500,
        ).execute()
    except Exception as e:
        logger.debug(f"retention_curve: API failed for {external_id} ({e})")
        return None

    rows = resp.get("rows") or []
    if not rows:
        return None
    # Rows: [(elapsed_ratio, watch_ratio), ...] sorted by elapsed_ratio ASC.
    # Normalize into a 100-slot vector by index.
    buckets: list[float] = []
    for r in rows:
        try:
            buckets.append(float(r[1] or 0.0))
        except Exception:
            buckets.append(0.0)
    cache.setdefault("curves", {})[external_id] = {
        "buckets": buckets,
        "fetched_at": int(now),
    }
    _save_cache(cache)
    return buckets


# --------------- analysis ---------------

def find_drop_zones(curve: list[float],
                    threshold: float = DROP_THRESHOLD,
                    duration_s: float = 45.0) -> list[dict]:
    """Find buckets where watch_ratio drops by more than `threshold` of the
    *current* viewership compared to the previous bucket.

    Returns a list of {start_s, end_s, drop_pct, ratio_before, ratio_after}.
    Drops are reported in seconds assuming `duration_s` total length —
    Shorts are typically 30-60s, so a per-bucket step is ~0.3-0.6s. We
    coalesce adjacent drops into a single zone for readability.
    """
    if not curve or len(curve) < 4:
        return []
    n = len(curve)
    sec_per_bucket = max(1e-3, duration_s / n)
    raw: list[tuple[int, float, float]] = []
    for i in range(1, n):
        before = curve[i - 1]
        after = curve[i]
        if before <= 0:
            continue
        drop = (before - after) / before  # fraction of remaining viewers lost
        if drop >= threshold:
            raw.append((i, before, after))
    if not raw:
        return []
    # Merge adjacent indices into runs.
    zones: list[dict] = []
    cur_start, cur_before, _last_after = raw[0]
    cur_end = cur_start
    cur_after = raw[0][2]
    for idx, before, after in raw[1:]:
        if idx == cur_end + 1:
            cur_end = idx
            cur_after = after
        else:
            zones.append({
                "start_s": round(cur_start * sec_per_bucket, 1),
                "end_s": round((cur_end + 1) * sec_per_bucket, 1),
                "drop_pct": round((cur_before - cur_after) / max(cur_before, 1e-6) * 100.0, 1),
                "ratio_before": round(cur_before, 3),
                "ratio_after": round(cur_after, 3),
            })
            cur_start, cur_before, cur_after = idx, before, after
            cur_end = idx
    zones.append({
        "start_s": round(cur_start * sec_per_bucket, 1),
        "end_s": round((cur_end + 1) * sec_per_bucket, 1),
        "drop_pct": round((cur_before - cur_after) / max(cur_before, 1e-6) * 100.0, 1),
        "ratio_before": round(cur_before, 3),
        "ratio_after": round(cur_after, 3),
    })
    return zones


def aggregate_recent_zones(top_n: int = DEFAULT_TOP_N,
                            min_views: int = MIN_VIEWS_FOR_CURVE) -> dict:
    """Aggregate drop zones across the last `top_n` published videos with
    enough views. Returns:
      {
        "common_zones": [(start_s, end_s, hits)],  # zones repeated in ≥ 2 videos
        "samples": int,
        "fetched_at": int(timestamp),
      }

    Cold-start fallback: if no video crosses ``min_views`` (typical for a
    young channel where avg views/video << 100), we drop the threshold
    progressively to ``min_views // 5`` and then to 1, taking up to
    ``top_n`` of the best-performing videos. This is noisier than the
    100-view baseline but it's the only way to bootstrap dangerzone
    learning on a small channel — otherwise the LLM never gets channel-
    specific retention hints until the channel is already past the
    cold-start phase that needed them most.
    """
    try:
        from core.db import db
        from core.models import Video, VideoStatus
    except Exception as e:
        logger.debug(f"retention_curve: db unavailable ({e})")
        return {"common_zones": [], "samples": 0, "fetched_at": int(time.time())}

    def _pick_rows(threshold: int):
        with db.get_session() as s:
            return (
                s.query(Video.external_id, Video.views)
                .filter(Video.status == VideoStatus.PUBLISHED)
                .filter(Video.external_id != None)  # noqa: E711
                .filter(Video.views >= threshold)
                .order_by(Video.views.desc())  # best-views first under cold start
                .limit(top_n)
                .all()
            )

    rows = _pick_rows(min_views)
    cold_start = False
    # Cascade down to lower thresholds if nothing matches at the
    # primary level. We stop at 1 view (anything ≥1 still produced
    # impressions and a real curve).
    for fallback in (max(1, min_views // 5), 1):
        if rows:
            break
        cold_start = True
        rows = _pick_rows(fallback)

    eids = [(r[0], int(r[1] or 0)) for r in rows if r[0]]
    if not eids:
        return {"common_zones": [], "samples": 0, "fetched_at": int(time.time())}
    if cold_start:
        logger.info(
            f"retention_curve: cold-start mode — using top {len(eids)} "
            f"videos by views (best={eids[0][1]}); zones will be noisier "
            f"until channel crosses {min_views} views/video"
        )

    # Collect per-video zones.
    all_zones: list[dict] = []
    for eid, _views in eids:
        c = fetch_curve(eid)
        if not c:
            continue
        all_zones.extend(find_drop_zones(c))

    # Bucket by 5-second windows (Shorts are short — 5s granularity is plenty).
    buckets: dict[int, int] = {}
    for z in all_zones:
        key = int(z["start_s"] // 5) * 5
        buckets[key] = buckets.get(key, 0) + 1
    common = sorted(
        [(k, k + 5, v) for k, v in buckets.items() if v >= 2],
        key=lambda t: -t[2],
    )
    out = {
        "common_zones": common[:5],
        "samples": len(eids),
        "fetched_at": int(time.time()),
    }
    cache = _load_cache()
    cache["zones"] = out
    _save_cache(cache)
    return out


# --------------- prompt injection ---------------

def dangerzones_prompt_fragment() -> str:
    """Return a system-prompt fragment instructing the script LLM to defend
    against this channel's known retention drop zones. Returns "" if no
    learned zones (cold start / fetch failure).

    Also checks the aggregate "first 3 seconds" retention and injects a
    critical warning if early drop-off is detected across recent videos.
    """
    if not getattr(settings, "RETENTION_AUTOFIX_ENABLED", True):
        return ""
    cache = _load_cache()
    zones = cache.get("zones") or {}
    fetched = int(zones.get("fetched_at") or 0)
    common = list(zones.get("common_zones") or [])

    # Refresh stale aggregate (best-effort, sync — kept under TTL anyway).
    if not common or (time.time() - fetched) > DANGERZONE_TTL_SECONDS:
        try:
            new = aggregate_recent_zones()
            common = list(new.get("common_zones") or [])
        except Exception as e:
            logger.debug(f"retention_curve: refresh failed ({e})")

    parts_out = []

    if common:
        # Format: "8-12 (lost in 4 videos), 22-26 (3)..."
        parts = [f"{int(s)}-{int(e)} сек (повторилось в {n} видео)"
                 for s, e, n in common[:3]]
        zones_text = "; ".join(parts)
        parts_out.append(
            "\n\n# RETENTION DANGER ZONES (выучено из аналитики этого канала)\n"
            f"На этом канале зрители стабильно отваливаются в зонах: {zones_text}.\n"
            "В эти секунды СЦЕНАРИЙ ОБЯЗАН содержать ОДИН из приёмов:\n"
            "  • резкий поворот / неочевидный факт ('но на самом деле…')\n"
            "  • открытый вопрос зрителю ('а вы бы так смогли?')\n"
            "  • визуальный/смысловой клиффхэнгер ('и тут произошло то, чего никто не ожидал')\n"
            "Не лить воду в этих секундах — это самая дорогая часть видео для удержания."
        )

    # ── First 3 seconds analysis ──
    # Check if aggregate retention in the very first buckets (0-3s) is below
    # the critical threshold. If so, the channel has a "scroll-past" problem.
    threshold = getattr(settings, "RETENTION_CRITICAL_DROP_THRESHOLD", 1.0)
    try:
        curves = cache.get("curves") or {}
        if curves:
            first3_avgs = []
            for _vid_id, curve_data in curves.items():
                buckets = curve_data.get("buckets") or []
                if len(buckets) >= 3:
                    first3_avgs.append(sum(buckets[:3]) / 3)
            if first3_avgs:
                channel_avg_first3 = sum(first3_avgs) / len(first3_avgs)
                if channel_avg_first3 < threshold:
                    parts_out.append(
                        "\n\n# ⚠️ CRITICAL: ПЕРВЫЕ 3 СЕКУНДЫ — ЗОНА ПОТЕРИ\n"
                        f"Средний retention первых 3 секунд на канале: {channel_avg_first3:.2f} "
                        f"(порог: {threshold:.2f}).\n"
                        "ОБЯЗАТЕЛЬНО начинай видео с ОДНОГО из приёмов:\n"
                        "  • Шокирующее число/процент ('87% разработчиков...')\n"
                        "  • Прямое обращение-провокация ('Перестань делать X')\n"
                        "  • Визуальный контраст ('Было → Стало за 5 секунд')\n"
                        "  • Личное признание ('Я потерял 3 часа из-за этой ошибки')\n"
                        "Первое предложение ОПРЕДЕЛЯЕТ, досмотрят ли видео. "
                        "Никаких вступлений, определений, 'Привет'. Сразу в суть."
                    )
    except Exception as e:
        logger.debug(f"retention_curve: first-3s check failed ({e})")

    return "".join(parts_out)
