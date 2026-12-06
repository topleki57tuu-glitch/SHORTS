"""
Series performance: compute sub-rate per series and decide whether the
"series-mode" lever beats single-shot videos.

Sub-rate = subs_gained / max(views, 1). YouTube's algorithm rewards channels
that convert viewers to subscribers, and series consistently beat one-offs at
this when the cliffhanger CTA is right. We track this so the scheduler can
auto-plan a NEW series the moment the active one finishes — but only if
series-mode is actually outperforming single-shots on this channel.
"""
from __future__ import annotations

from typing import Iterable

from core.db import db
from core.logger import logger
from core.models import Video


def _stats_for_ids(ids: Iterable[int]) -> tuple[float, int]:
    """Return (avg_sub_rate, sample_size) — values pulled inside the session
    to avoid DetachedInstanceError."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return 0.0, 0
    with db.get_session() as s:
        rows = s.query(Video.views, Video.subs_gained).filter(Video.id.in_(ids)).all()
    rates: list[float] = []
    for views, subs in rows:
        views = int(views or 0)
        subs = int(subs or 0)
        if views < 50:        # too small a sample is just noise
            continue
        rates.append(subs / views)
    if not rates:
        return 0.0, 0
    return sum(rates) / len(rates), len(rates)


def series_stats() -> dict:
    """Return per-series sub-rate snapshot + a non-series baseline.

    Shape:
      {
        "by_series": {sid: {"theme": ..., "sub_rate": float, "n": int}},
        "non_series": {"sub_rate": float, "n": int},
        "best_series": sid | None,
      }
    """
    out: dict = {"by_series": {}, "non_series": {"sub_rate": 0.0, "n": 0}, "best_series": None}
    try:
        from core.series import snapshot
    except Exception as e:
        logger.debug(f"series_perf: series module unavailable ({e})")
        return out

    snap = snapshot() or {}
    series = (snap.get("series") or {})

    series_video_ids: set[int] = set()
    for sid, s in series.items():
        ep_ids = [int(ep["video_id"]) for ep in (s.get("episodes") or [])
                  if ep.get("video_id")]
        series_video_ids.update(ep_ids)
        rate, n = _stats_for_ids(ep_ids)
        out["by_series"][sid] = {
            "theme": s.get("theme", sid),
            "sub_rate": rate,
            "n": n,
            "episodes_total": len(s.get("episodes") or []),
        }

    # Non-series baseline = all videos NOT in any series.
    with db.get_session() as ses:
        all_ids = [row[0] for row in ses.query(Video.id).all()]
    non_series_ids = [i for i in all_ids if i not in series_video_ids]
    rate, n = _stats_for_ids(non_series_ids)
    out["non_series"] = {"sub_rate": rate, "n": n}

    # Pick best series (>= 3 episodes with views) by sub-rate.
    candidates = [(sid, d) for sid, d in out["by_series"].items() if d["n"] >= 3]
    if candidates:
        candidates.sort(key=lambda kv: kv[1]["sub_rate"], reverse=True)
        out["best_series"] = candidates[0][0]
    return out


def series_mode_wins() -> bool:
    """True if series-mode is clearly outperforming single-shots on sub-rate."""
    s = series_stats()
    best = s.get("best_series")
    if not best:
        return False
    s_rate = s["by_series"][best]["sub_rate"]
    base_rate = s["non_series"]["sub_rate"]
    if s["non_series"]["n"] < 5:
        # Not enough single-shot data → trust series if it has any positive rate.
        return s_rate > 0.0
    return s_rate > base_rate * 1.10  # 10% lift threshold to avoid noise


# --------------- Saga spawn from viral hit ---------------

# Tunables — can be overridden by Settings if you want.
VIRAL_MIN_VIEWS = 500          # below this, retention numbers are noisy
VIRAL_MIN_RETENTION = 60.0     # avg_view_pct (0..100); 60+ is a strong hit
VIRAL_LOOKBACK_DAYS = 7        # only react to recent winners
SAGA_EPISODES = 6              # how many episodes to spin off a hit


def _used_seed_ids() -> set[int]:
    """Read which video_ids have already seeded a saga (avoids loops)."""
    try:
        from core.series import _load
    except Exception:
        return set()
    d = _load() or {}
    raw = d.get("saga_seed_video_ids") or []
    return {int(x) for x in raw if x}


def _record_seed(video_id: int) -> None:
    try:
        from core.series import _load, _save, _lock
    except Exception:
        return
    with _lock:
        d = _load() or {}
        seeds = list(d.get("saga_seed_video_ids") or [])
        if video_id not in seeds:
            seeds.append(int(video_id))
        # Keep last 200 to bound the list.
        d["saga_seed_video_ids"] = seeds[-200:]
        _save(d)


def find_viral_hit_seed() -> tuple[int, str] | None:
    """Return (video_id, topic) of a recent high-retention published video that
    hasn't already been used as a saga seed. None if nothing qualifies.
    """
    import datetime as _dt
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=VIRAL_LOOKBACK_DAYS)
    used = _used_seed_ids()
    try:
        with db.get_session() as s:
            rows = (
                s.query(Video.id, Video.topic, Video.views, Video.avg_view_pct,
                        Video.published_at)
                .filter(Video.published_at != None)  # noqa: E711
                .filter(Video.published_at >= cutoff)
                .filter(Video.views >= VIRAL_MIN_VIEWS)
                .filter(Video.avg_view_pct >= VIRAL_MIN_RETENTION)
                .all()
            )
    except Exception as e:
        logger.debug(f"saga: db query failed ({e})")
        return None
    candidates = [
        (int(r[0]), str(r[1] or ""), int(r[2] or 0), float(r[3] or 0.0))
        for r in rows
        if r[0] not in used and r[1]
    ]
    if not candidates:
        return None
    # Rank by retention first (signals "people watch the whole thing"),
    # views second.
    candidates.sort(key=lambda c: (c[3], c[2]), reverse=True)
    vid_id, topic, views, ret = candidates[0]
    logger.info(
        f"saga: viral hit candidate #{vid_id} '{topic[:60]}' "
        f"views={views} retention={ret:.1f}%"
    )
    return vid_id, topic


async def maybe_spawn_saga_from_hit() -> str | None:
    """If there's no active series with queued eps AND a viral hit exists,
    LLM-plan a saga seeded by that hit's topic. Returns new series_id or None.
    """
    try:
        from core.series import snapshot, plan_series
    except Exception as e:
        logger.debug(f"saga: series module unavailable ({e})")
        return None

    snap = snapshot() or {}
    sid = snap.get("active_series")
    series = snap.get("series") or {}
    active = series.get(sid) if sid else None
    if active:
        eps = active.get("episodes") or []
        if any(e.get("status") in (None, "queued", "pending", "failed") for e in eps):
            # Active series still has work to do; don't displace it.
            return None

    seed = find_viral_hit_seed()
    if not seed:
        return None
    vid_id, topic = seed

    # Use the hit's exact topic phrasing as the saga theme — the LLM planner
    # then breaks it into N escalating episodes.
    new_sid = await plan_series(topic, n=SAGA_EPISODES)
    if new_sid:
        _record_seed(vid_id)
        logger.info(
            f"saga: spawned series {new_sid} from viral hit video #{vid_id}"
        )
    return new_sid


async def maybe_auto_plan_next(themes: list[str] | None = None) -> str | None:
    """When the active series is finished and series-mode wins, auto-plan a new one.

    `themes` is an optional pool to pick from; falls back to a sensible default.
    Returns the new series_id, or None if no action was taken.
    """
    try:
        from core.series import snapshot, plan_series
    except Exception as e:
        logger.debug(f"series_perf: auto_plan unavailable ({e})")
        return None
    snap = snapshot() or {}
    sid = snap.get("active_series")
    series = snap.get("series") or {}
    active = series.get(sid) if sid else None
    if active:
        # Still has queued episodes → nothing to plan.
        eps = active.get("episodes") or []
        if any(e.get("status") in (None, "queued", "pending", "failed") for e in eps):
            return None

    if not series_mode_wins():
        logger.info("series_perf: series-mode does not beat single-shots; skipping auto-plan")
        return None

    pool = themes or [
        "Скрытые фишки Python для продвинутых",
        "Как ИИ-ассистенты меняют работу разработчика",
        "Нейросети, которыми реально пользуются на работе",
        "Тёмная сторона популярных AI-инструментов",
        "Что нужно знать про AI-агентов в 2026",
    ]
    # Cycle through pool: pick a theme not used as a series before.
    used = {s.get("theme", "").strip().lower() for s in series.values()}
    for theme in pool:
        if theme.strip().lower() not in used:
            new_sid = await plan_series(theme, n=7)
            if new_sid:
                logger.info(f"series_perf: auto-planned new series '{theme}' -> {new_sid}")
                return new_sid
            break
    return None
