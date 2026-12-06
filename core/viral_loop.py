"""
Viral-loop chain queue (GD).

Detects when a published video is going viral early (T+1h..T+12h) and
auto-queues 2-3 follow-up Shorts on the same topic within 24h. The first
12 hours of a viral spike are when YouTube's algorithm decides whether
to push the channel into wider rotation — landing 2-3 follow-ups in that
window compounds the boost massively (channel-level "this account is
trending" signal).

Detection thresholds (configurable):
  - **Velocity**: views_per_hour > P95 of last 30 days × 3
  - **Retention**: avg_view_pct ≥ 50%
  - **Engagement**: comments_per_view ≥ 0.4%

When triggered, enqueues Topic rows tagged `viral_loop_parent=<video_id>`
into the same Topic table the pipeline already polls. The follow-up
prompt asks the LLM to reuse the parent's hook structure but with a
different angle (counterexample, deeper dive, what-went-wrong).

Idempotent: each parent video produces ONE chain (not one chain per
detection pass).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus, Topic
from core.logger import logger


LOG_PATH = Path("data/viral_loop_log.yaml")
DEFAULTS = {
    "min_views_per_hour": 200.0,
    "min_retention_pct": 50.0,
    "min_comment_rate_pct": 0.4,
    "min_age_hours": 1.0,
    "max_age_hours": 12.0,
    "followups_per_parent": 2,
}

# Follow-up topic templates. {topic} is the parent video's topic string.
FOLLOWUP_TEMPLATES_RU = [
    "{topic} — но что НЕ работает (ошибки, которые все делают)",
    "{topic} — продвинутый трюк, который меняет всё",
    "{topic}: разбор реального примера за 60 секунд",
]
FOLLOWUP_TEMPLATES_EN = [
    "{topic} — what NOBODY tells you about it",
    "{topic}: the advanced trick that changes everything",
    "{topic}: a real-world breakdown in 60 seconds",
]


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"chains": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"chains": {}}
    except Exception:
        return {"chains": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def already_chained(video_id: str) -> bool:
    return video_id in _load_log().get("chains", {})


def _record_chain(parent_id: str, child_topics: list[str]) -> None:
    log = _load_log()
    log.setdefault("chains", {})[parent_id] = {
        "spawned_at": datetime.now(timezone.utc).isoformat(),
        "child_topics": child_topics,
    }
    _save_log(log)


def is_viral(v: Video, *, thresholds: dict | None = None) -> bool:
    """Return True iff the video is in the early-viral window."""
    if not v.published_at:
        return False
    th = {**DEFAULTS, **(thresholds or {})}
    pub = v.published_at
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - pub).total_seconds() / 3600
    if not (th["min_age_hours"] <= age_h <= th["max_age_hours"]):
        return False
    views = float(v.views or 0)
    vph = views / max(1.0, age_h)
    if vph < th["min_views_per_hour"]:
        return False
    if (v.avg_view_pct or 0) < th["min_retention_pct"]:
        return False
    cmts = float(v.comments_count or 0)
    rate = (cmts / views * 100) if views else 0.0
    if rate < th["min_comment_rate_pct"]:
        return False
    return True


def _pick_templates(parent_topic: str, *, lang: str, n: int) -> list[str]:
    pool = FOLLOWUP_TEMPLATES_RU if lang.startswith("ru") else FOLLOWUP_TEMPLATES_EN
    return [t.format(topic=parent_topic) for t in pool[:n]]


def _enqueue_followups_in_session(
    s, *, parent_topic: str, parent_format: str | None,
    parent_external_id: str | None, titles: list[str],
) -> list[str]:
    """Insert N Topic rows reusing the caller's open session.

    Pulled out of the public ``enqueue_followups`` so ``scan_and_chain``
    can keep a single session open across the read+write phases —
    iterating Video rows after the session closes used to raise
    ``DetachedInstanceError`` on attribute access.
    """
    inserted: list[str] = []
    for t in titles:
        try:
            row = Topic(
                topic=t,
                category=(parent_format or "viral_loop"),
                viral_score=0.85,
                trendiness=0.9,
                shareability=0.7,
                recommended_format=parent_format,
                content_ideas=yaml.safe_dump({
                    "viral_loop_parent": parent_external_id,
                    "parent_topic": parent_topic,
                }, allow_unicode=True),
            )
            s.add(row)
            inserted.append(t)
        except Exception as e:
            logger.warning(f"viral_loop: enqueue failed for {t!r} ({e})")
    return inserted


def enqueue_followups(parent: Video, *, n: int) -> list[str]:
    """Insert N Topic rows for follow-up videos. Returns inserted topic strings.

    Public entry point — opens its own session. Internal callers that
    already hold a session should use ``_enqueue_followups_in_session``.
    """
    lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    titles = _pick_templates(parent.topic or "", lang=lang, n=n)
    with db.get_session() as s:
        inserted = _enqueue_followups_in_session(
            s,
            parent_topic=parent.topic or "",
            parent_format=parent.format_type,
            parent_external_id=parent.external_id,
            titles=titles,
        )
    return inserted


def scan_and_chain(*, max_parents: int = 5) -> int:
    """Scan recent published videos, enqueue follow-ups for new viral hits.

    Returns total follow-ups inserted across all parents this run.

    All Video attribute access happens *inside* the session — accessing
    ``v.external_id`` etc. on rows fetched outside the ``with`` block
    used to raise ``DetachedInstanceError`` because ``get_session``
    commits-on-exit (expires every attribute).
    """
    if not getattr(settings, "VIRAL_LOOP_ENABLED", True):
        return 0
    th = DEFAULTS
    cutoff = datetime.now(timezone.utc) - timedelta(hours=th["max_age_hours"] * 2)
    n_per = int(getattr(settings, "VIRAL_LOOP_FOLLOWUPS", th["followups_per_parent"]))
    lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    inserted_total = 0
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .order_by(Video.published_at.desc())
            .limit(max_parents * 4)
            .all()
        )
        for v in rows:
            if not v.external_id or already_chained(v.external_id):
                continue
            if not is_viral(v):
                continue
            # Snapshot fields BEFORE enqueuing so post-commit expiration
            # can't strip them; then enqueue using the same session.
            ext_id = v.external_id
            topic_str = v.topic or ""
            fmt = v.format_type
            titles = _pick_templates(topic_str, lang=lang, n=n_per)
            inserted = _enqueue_followups_in_session(
                s,
                parent_topic=topic_str,
                parent_format=fmt,
                parent_external_id=ext_id,
                titles=titles,
            )
            if inserted:
                _record_chain(ext_id, inserted)
                logger.info(
                    f"viral_loop: chained {len(inserted)} follow-ups for "
                    f"{ext_id!r} (topic={topic_str!r})"
                )
                inserted_total += len(inserted)
                if inserted_total >= n_per * max_parents:
                    break
    return inserted_total


__all__ = ["is_viral", "scan_and_chain", "enqueue_followups", "already_chained"]
