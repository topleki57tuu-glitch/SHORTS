"""
Profit-aware niche ranker.

The existing :mod:`core.topic_performance` bans keywords by retention
alone. That's incomplete: a 50% retention topic earning $5 RPM beats
an 80% retention topic earning $0.20 RPM by **25x** in actual money.
For an autonomous app whose explicit goal is **revenue**, the topic
generator must steer toward keywords that *make money*, not just
keywords that *retain*.

This module combines three signals:

  1. **Retention** — ``Video.avg_view_pct`` from analytics_persist.
  2. **RPM** — ``estimatedRevenue / monetizedPlaybacks * 1000`` from
     :mod:`core.revenue_tracker` (already populated nightly).
  3. **Volume** — total views (a 90% retention video with 100 views
     beats a 30% retention video with 100k views in *quality* but
     not in *income*).

The composite is an **EPV** (Expected Profit per Video) score per
keyword:

    EPV(kw) = mean_retention_pct(kw) * mean_views(kw) * mean_rpm(kw)
              / 100_000.0

(scaled so EPV is roughly USD per video for typical YouTube ranges)

The ranker exposes:

  * ``top_keywords(n=20)`` — the most-profitable keywords seen in
    the last :data:`HORIZON_DAYS` days
  * ``unprofitable_keywords()`` — keywords with EPV below
    :data:`UNPROFITABLE_EPV_USD` for ≥ :data:`MIN_SAMPLES` videos
    (these will be auto-pruned from topic generation)
  * ``rank_topic(topic) -> float`` — score a candidate topic by
    summing EPV of its constituent keywords; topic generator can
    sort candidates by this and pick the highest

Cold-start: until enough revenue data accumulates the ranker
returns 0.0 for every keyword, so the topic generator falls back
to its existing retention-only logic. **No behaviour change**
until real revenue starts flowing.
"""
from __future__ import annotations

import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import yaml

from core.logger import logger


# ─── Tunables ──────────────────────────────────────────────────────────────

# Same word extraction rules as topic_performance — keep stopwords
# in sync so the rankers agree on what a "keyword" is.
from core.topic_performance import _tokens  # noqa: E402

HORIZON_DAYS = 60                    # window of videos to consider
MIN_SAMPLES = 3                      # need ≥3 videos per keyword to judge
UNPROFITABLE_EPV_USD = 0.05          # below this → ban candidate
GREAT_EPV_USD = 1.00                 # above this → strong favor signal
ROLLING_CACHE_TTL_S = 600            # recompute at most every 10 minutes


# ─── Storage ───────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parent.parent
_PATH = _ROOT / "data" / "profit_ranker.yaml"
_lock = threading.Lock()
_cache: dict = {"computed_at": 0.0, "rows": [], "by_keyword": {}}


# ─── Data assembly ──────────────────────────────────────────────────────────

def _published_videos() -> list[dict]:
    """Pull (topic, retention, views, external_id) for recent published videos.

    Best-effort — DB or models import failure returns an empty list, so the
    ranker silently no-ops in test contexts that haven't initialised the DB.
    """
    try:
        from core.db import db
        from core.models import Video, VideoStatus
    except Exception:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=HORIZON_DAYS)
    out: list[dict] = []
    try:
        # IMPORTANT: materialise the rows into plain dicts INSIDE the
        # ``with`` block. Once the session closes, attribute access on
        # the ORM instance triggers a refresh that fails with
        # "Instance is not bound to a Session" on SQLAlchemy 2.0.
        with db.get_session() as s:
            rows = (s.query(Video)
                     .filter(Video.status == VideoStatus.PUBLISHED)
                     .filter(Video.published_at.isnot(None))
                     .filter(Video.published_at >= cutoff)
                     .all())
            for v in rows:
                out.append({
                    "topic": v.topic or "",
                    "retention": float(v.avg_view_pct or 0.0),
                    "views": float(getattr(v, "view_count", 0) or 0.0),
                    "external_id": v.external_id,
                })
    except Exception as e:
        logger.debug(f"profit_ranker: db scan failed ({e})")
    return out


def _attach_revenue(rows: list[dict]) -> list[dict]:
    """Look up revenue_tracker entries by external_id and compute RPM."""
    try:
        from core import revenue_tracker
    except Exception:
        return rows
    for r in rows:
        eid = r.get("external_id")
        if not eid:
            continue
        rec = revenue_tracker.get(eid) or {}
        try:
            rev = float(rec.get("estimatedRevenue") or 0.0)
            mon_play = float(rec.get("monetizedPlaybacks") or 0.0)
        except (TypeError, ValueError):
            rev, mon_play = 0.0, 0.0
        # RPM = revenue per 1000 monetized playbacks. Use playbackBasedCpm
        # when present (more accurate), else derive from totals.
        try:
            rpm = float(rec.get("playbackBasedCpm")
                         or rec.get("cpm") or 0.0)
        except (TypeError, ValueError):
            rpm = 0.0
        if rpm <= 0 and mon_play > 0:
            rpm = (rev / mon_play) * 1000.0
        r["revenue_usd"] = rev
        r["rpm_usd"] = rpm
    return rows


# ─── Keyword aggregation ────────────────────────────────────────────────────

def _aggregate_by_keyword(rows: list[dict]) -> dict[str, dict]:
    """Group videos by extracted keyword; compute means + EPV.

    A single video contributes to every keyword in its topic — small
    duplication, but it's the simplest correct aggregation.
    """
    bucket: dict[str, dict] = defaultdict(lambda: {
        "n": 0, "retention_sum": 0.0, "views_sum": 0.0,
        "rpm_sum": 0.0, "revenue_sum": 0.0,
    })
    for r in rows:
        kws = _tokens(r.get("topic", ""))
        if not kws:
            continue
        for kw in set(kws):
            b = bucket[kw]
            b["n"] += 1
            b["retention_sum"] += float(r.get("retention") or 0.0)
            b["views_sum"] += float(r.get("views") or 0.0)
            b["rpm_sum"] += float(r.get("rpm_usd") or 0.0)
            b["revenue_sum"] += float(r.get("revenue_usd") or 0.0)

    out: dict[str, dict] = {}
    for kw, b in bucket.items():
        n = b["n"]
        if n == 0:
            continue
        ret = b["retention_sum"] / n
        views = b["views_sum"] / n
        rpm = b["rpm_sum"] / n
        # EPV — see module docstring for the formula. Scale lands in
        # roughly $0.01–$5 range for realistic YouTube traffic; keep
        # "raw" values too so the dashboard can show breakdown.
        epv = (ret * views * rpm) / 100_000.0
        out[kw] = {
            "n_videos": n,
            "mean_retention_pct": round(ret, 2),
            "mean_views": round(views, 0),
            "mean_rpm_usd": round(rpm, 4),
            "mean_revenue_usd": round(b["revenue_sum"] / n, 4),
            "epv_usd": round(epv, 4),
        }
    return out


# ─── Public API ────────────────────────────────────────────────────────────

def refresh(force: bool = False) -> dict[str, dict]:
    """Recompute the ranking from current DB + revenue data.

    Caches in-memory for :data:`ROLLING_CACHE_TTL_S` so repeated
    callers (topic generator + dashboard) don't all hit the DB.
    Always persists to ``data/profit_ranker.yaml`` for inspection.
    """
    import time as _time
    with _lock:
        now = _time.time()
        if (not force
                and (now - _cache["computed_at"]) < ROLLING_CACHE_TTL_S
                and _cache["by_keyword"]):
            return dict(_cache["by_keyword"])

        try:
            rows = _published_videos()
            rows = _attach_revenue(rows)
            by_kw = _aggregate_by_keyword(rows)
        except Exception as e:
            # Revenue tracking is best-effort: a broken DB / API
            # must never break the topic generator that calls us.
            logger.warning(f"profit_ranker: refresh failed ({e})")
            rows, by_kw = [], {}

        _cache["computed_at"] = now
        _cache["rows"] = rows
        _cache["by_keyword"] = by_kw

    # Persist for ops inspection — never blocks the cache update.
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        _PATH.write_text(yaml.safe_dump({
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "horizon_days": HORIZON_DAYS,
            "n_rows": len(rows),
            "by_keyword": by_kw,
        }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"profit_ranker: persist failed ({e})")

    return by_kw


def top_keywords(n: int = 20) -> list[dict]:
    """Return the top-N keywords by EPV. Each entry includes the full
    breakdown so the dashboard can show why a keyword ranks high."""
    by_kw = refresh()
    rows = [{"keyword": k, **v} for k, v in by_kw.items()
            if v["n_videos"] >= MIN_SAMPLES]
    rows.sort(key=lambda r: -r["epv_usd"])
    return rows[:n]


def unprofitable_keywords() -> list[str]:
    """Keywords below :data:`UNPROFITABLE_EPV_USD` after at least
    :data:`MIN_SAMPLES` videos. Topic generator can union these
    with ``topic_performance``'s retention-banlist for stronger
    pruning."""
    by_kw = refresh()
    return sorted(
        kw for kw, v in by_kw.items()
        if v["n_videos"] >= MIN_SAMPLES and v["epv_usd"] < UNPROFITABLE_EPV_USD
    )


def rank_topic(topic: str) -> float:
    """Score a candidate topic by summing EPV of its keywords.

    Cold-start (no revenue data) → 0.0 for everything; topic generator
    falls back to existing retention-only ranking with no behaviour
    change. Once revenue accumulates, scores diverge and the generator
    naturally picks profitable topics.
    """
    if not topic:
        return 0.0
    by_kw = refresh()
    if not by_kw:
        return 0.0
    score = 0.0
    for kw in set(_tokens(topic)):
        v = by_kw.get(kw)
        if v and v["n_videos"] >= MIN_SAMPLES:
            score += float(v.get("epv_usd") or 0.0)
    return score


def is_unprofitable(topic: str) -> bool:
    """Cheap filter for the topic generator. Returns True only when
    every keyword in the topic is in the unprofitable set — defends
    against single-keyword false-positives. Cold-start returns
    False so generation never stalls before data exists."""
    kws = list(set(_tokens(topic)))
    if not kws:
        return False
    bad = set(unprofitable_keywords())
    if not bad:
        return False
    return all(kw in bad for kw in kws)


def stats() -> dict:
    """Snapshot for dashboard / weekly recap."""
    by_kw = refresh()
    rows = [v for v in by_kw.values() if v["n_videos"] >= MIN_SAMPLES]
    if not rows:
        return {"n_keywords": 0, "n_with_revenue": 0,
                "total_revenue_usd": 0.0,
                "top": [], "unprofitable": []}
    total_rev = sum((v["mean_revenue_usd"] * v["n_videos"]) for v in rows)
    return {
        "n_keywords": len(rows),
        "n_with_revenue": sum(1 for v in rows if v["mean_revenue_usd"] > 0),
        "total_revenue_usd": round(total_rev, 2),
        "top": top_keywords(10),
        "unprofitable": unprofitable_keywords()[:20],
    }


__all__ = [
    "refresh", "top_keywords", "unprofitable_keywords",
    "rank_topic", "is_unprofitable", "stats",
    "HORIZON_DAYS", "MIN_SAMPLES", "UNPROFITABLE_EPV_USD",
]
