"""
Hook formula performance tracking.

Stores `data/hook_perf.yaml`:
  videos:
    "<video_id>": "<formula_id>"
  weights:                          # cached, refreshed periodically
    "<formula_id>": 0.62             # 0..1 combined score
  detail:                           # for debugging / dashboard
    "<formula_id>":
      retention_pct: 64.2
      sub_rate_pct: 1.8
      n_samples: 4

`record_choice(video_id, formula_id)` is called in the generator immediately
after a formula is picked.

`refresh_weights()` walks all videos with both an external_id (i.e. published)
and recorded formula, fetches retention + subscribersGained via youtube_analytics,
combines them into a single score (40% retention + 60% sub-rate, normalized) and
writes back. Sub-rate is what actually grows the channel; retention helps keep
weight on hooks that hold attention.

`formula_weights()` returns the cached map for `pick_formula()`.
"""

import threading
from pathlib import Path

import yaml

from core.db import db
from core.logger import logger
from core.models import Video


PERF_PATH = Path(__file__).resolve().parent.parent / "data" / "hook_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2  # need at least N videos before a formula is trusted


def _load() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("videos", {})
        data.setdefault("weights", {})
        return data
    except Exception as e:
        logger.warning(f"hook_perf load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save(data: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def record_choice(video_id: int, formula_id: str) -> None:
    with _lock:
        data = _load()
        data["videos"][str(video_id)] = formula_id
        _save(data)


def formula_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def refresh_weights() -> dict[str, float]:
    """Recompute average retention per formula from published videos."""
    data = _load()
    by_video = data.get("videos") or {}
    if not by_video:
        return {}

    # Match recorded formula -> external video id.
    with db.get_session() as session:
        rows = [
            (v.id, v.external_id)
            for v in session.query(Video).filter(Video.external_id.isnot(None)).all()
        ]
    eid_for_id = {vid: ext for vid, ext in rows if ext}

    eids = [eid_for_id[int(v)] for v in by_video.keys()
            if int(v) in eid_for_id and eid_for_id[int(v)]]
    if not eids:
        return formula_weights()

    try:
        from core.youtube_analytics import fetch_retention
        analytics = fetch_retention(eids, days=90)
    except Exception as e:
        logger.debug(f"hook_perf: youtube_analytics unavailable ({e})")
        analytics = {}

    # formula -> list of (retention_pct, sub_rate)  where sub_rate = subs_gained / views
    buckets: dict[str, list[tuple[float, float]]] = {}
    for vid_str, fid in by_video.items():
        try:
            vid = int(vid_str)
        except (TypeError, ValueError):
            continue
        ext = eid_for_id.get(vid)
        if not ext:
            continue
        a = analytics.get(ext, {})
        views = int(a.get("views", 0) or 0)
        ret = float(a.get("avg_view_percentage", 0.0) or 0.0)
        subs = int(a.get("subscribers_gained", 0) or 0)
        if ret <= 0 and views == 0:
            continue
        sub_rate = (subs / views) if views > 0 else 0.0  # ~0.005-0.05 typical
        buckets.setdefault(fid, []).append((ret, sub_rate))

    # Score model:
    #   * Steady state (mature channel with subs flowing in): 40% retention
    #     + 60% sub-rate. Sub-rate is the actual business KPI; retention
    #     is the leading indicator.
    #   * Cold start (no formula has gained any subscribers yet — common
    #     for the first ~100 videos of a new channel): fall back to a
    #     blend of retention AND views. Without the views term every
    #     formula whose retention saturates at 100% would get the same
    #     score (a real bug observed in prod: all 12 formulas at exactly
    #     0.4 with 87 videos of data — bandit had zero differentiation).
    #
    # We detect cold-start by checking whether ANY bucket has a positive
    # average sub-rate. As soon as the first formula starts producing
    # subs, the scoring quietly transitions back to the sub-rate-led mix.
    SUB_RATE_TARGET = 0.05
    VIEWS_TARGET = 100  # normalize avg views/video against this (Shorts baseline)
    any_subs = any(
        len(s) >= MIN_SAMPLES and (sum(x[1] for x in s) / len(s)) > 0
        for s in buckets.values()
    )

    # Cold-start path also wants per-formula view-counts. Build that map
    # in one extra DB scan (cheap — we already have video_ids in memory).
    views_by_formula: dict[str, list[int]] = {}
    if not any_subs:
        try:
            from core.models import Video as _V
            with db.get_session() as session:
                view_rows = {
                    int(v.id): int(v.views or 0)
                    for v in session.query(_V).filter(_V.views.isnot(None)).all()
                }
            for vid_str, fid in by_video.items():
                try:
                    v = view_rows.get(int(vid_str), 0)
                except (TypeError, ValueError):
                    continue
                if v > 0:
                    views_by_formula.setdefault(fid, []).append(v)
        except Exception as e:
            logger.debug(f"hook_perf: views fetch failed in cold-start ({e})")

    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for fid, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg_ret = sum(s[0] for s in samples) / len(samples)        # 0..100
        avg_sub = sum(s[1] for s in samples) / len(samples)        # 0..1 fractional
        ret_norm = min(1.0, max(0.0, avg_ret / 100.0))
        sub_norm = min(1.0, max(0.0, avg_sub / SUB_RATE_TARGET))

        if any_subs:
            score = 0.4 * ret_norm + 0.6 * sub_norm
        else:
            # Cold-start: 70% retention + 30% normalized views. This gives
            # differentiation between formulas long before subs start
            # flowing. The retention term still dominates, so a high-
            # retention/low-view formula beats a viral-but-bounce formula.
            view_samples = views_by_formula.get(fid, [])
            avg_views = (sum(view_samples) / len(view_samples)
                         if view_samples else 0)
            views_norm = min(1.0, avg_views / VIEWS_TARGET)
            score = 0.7 * ret_norm + 0.3 * views_norm

        weights[fid] = round(score, 3)
        detail[fid] = {
            "retention_pct": round(avg_ret, 1),
            "sub_rate_pct": round(avg_sub * 100.0, 3),
            "n_samples": len(samples),
        }
        if not any_subs:
            detail[fid]["avg_views"] = round(
                (sum(views_by_formula.get(fid, [])) /
                 max(1, len(views_by_formula.get(fid, [])))), 1
            )
            detail[fid]["mode"] = "cold_start"

    with _lock:
        data = _load()
        data["weights"] = weights
        data["detail"] = detail
        _save(data)
    logger.info(f"hook_perf weights refreshed: {weights}")
    return weights
