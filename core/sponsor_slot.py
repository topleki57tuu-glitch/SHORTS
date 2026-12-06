"""
Sponsor-slot availability detector (FA).

Flags videos (and topics) eligible for a paid sponsor slot. A video is
"slot-ready" when it crosses thresholds on:

  - **Views in 48h** — minimum reach for a sponsor to bite.
  - **Retention** — ≥ 50% AVD signals a real audience, not just a viral
    spike of swipers.
  - **Brand-safe** — script passes the FG content filter at the
    advertiser-friendly threshold (score < 0.3).
  - **Engagement** — likes/views ratio ≥ 4% (rough heuristic).

This module surfaces a ranked list of slot-ready videos that the operator
can pitch to sponsors (or auto-pitch via `core.sponsor_deck`). The output
is also exposed via Telegram admin command `/sponsor_ready` and persisted
to `data/sponsor_slots.yaml` for the weekly report.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.brand_safe import evaluate as brand_evaluate
from core.logger import logger


LOG_PATH = Path("data/sponsor_slots.yaml")

DEFAULTS = {
    "min_views_48h": 5000,
    "min_retention_pct": 50.0,
    "min_engagement_pct": 4.0,
    "max_brand_risk": 0.30,
    "min_age_hours": 48,
    "max_age_days": 14,
}


def _thresholds() -> dict:
    return {
        "min_views_48h": getattr(settings, "SPONSOR_MIN_VIEWS_48H", DEFAULTS["min_views_48h"]),
        "min_retention_pct": getattr(settings, "SPONSOR_MIN_RETENTION_PCT", DEFAULTS["min_retention_pct"]),
        "min_engagement_pct": getattr(settings, "SPONSOR_MIN_ENGAGEMENT_PCT", DEFAULTS["min_engagement_pct"]),
        "max_brand_risk": getattr(settings, "SPONSOR_MAX_BRAND_RISK", DEFAULTS["max_brand_risk"]),
        "min_age_hours": DEFAULTS["min_age_hours"],
        "max_age_days": DEFAULTS["max_age_days"],
    }


def _engagement_pct(v: Video) -> float:
    try:
        views = float(v.views or 0)
        likes = float(v.likes or 0)
        if views < 1:
            return 0.0
        return likes / views * 100.0
    except Exception:
        return 0.0


def evaluate_video(v: Video, *, thresholds: dict | None = None) -> dict:
    """Score one video. Returns a dict with `ready` bool and per-check status."""
    th = thresholds or _thresholds()
    views = int(v.views or 0)
    retention = float(v.avg_view_pct or 0.0)
    engagement = _engagement_pct(v)
    script = v.script or ""
    brand = brand_evaluate(script)
    brand_score = float(brand.get("score") or 0.0)
    checks = {
        "views": views >= th["min_views_48h"],
        "retention": retention >= th["min_retention_pct"],
        "engagement": engagement >= th["min_engagement_pct"],
        "brand_safe": brand_score <= th["max_brand_risk"],
    }
    return {
        "video_id": v.external_id,
        "topic": v.topic,
        "views": views,
        "retention_pct": round(retention, 1),
        "engagement_pct": round(engagement, 2),
        "brand_risk": round(brand_score, 3),
        "checks": checks,
        "ready": all(checks.values()),
    }


def list_ready(*, limit: int = 20) -> list[dict]:
    """Return slot-ready videos, sorted by views desc."""
    th = _thresholds()
    now = datetime.now(timezone.utc)
    cutoff_min = now - timedelta(hours=th["min_age_hours"])
    cutoff_max = now - timedelta(days=th["max_age_days"])
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at.isnot(None))
            .filter(Video.published_at <= cutoff_min)
            .filter(Video.published_at >= cutoff_max)
            .order_by(Video.views.desc().nullslast())
            .limit(200)
            .all()
        )
        # Evaluate INSIDE the session — ``evaluate_video`` reads several
        # ORM attributes (views, likes, avg_view_pct, script, …) and
        # returns a plain dict, so the resulting list is detach-safe.
        # Doing this after the ``with`` block triggered DetachedInstanceError.
        results = [evaluate_video(v, thresholds=th) for v in rows]
    ready = [r for r in results if r["ready"]]
    ready.sort(key=lambda r: r["views"], reverse=True)
    return ready[:limit]


def persist_snapshot() -> int:
    """Compute current ready-list and write to disk. Returns count."""
    ready = list_ready()
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "ready": ready,
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    logger.info(f"sponsor_slot: {len(ready)} slot-ready videos persisted")
    return len(ready)


__all__ = ["evaluate_video", "list_ready", "persist_snapshot"]
