"""
Reply-mining → topic queue auto-feed (GE).

`core.comment_topics.mine_top_questions()` already pulls the most-asked
viewer questions from comments and stores them in
`data/comment_topics.yaml`. This module bridges that pile to the actual
Topic table so the pipeline picks them as next videos automatically.

Per run:
  1. Pull peek_next() up to N candidates from comment_topics.
  2. Filter:
     - Already in Topic table (string match, case-insensitive).
     - In the last `MIN_DAYS_BETWEEN_RETRY` we already published a
       similar topic (Levenshtein > 0.8 on lowercase).
     - Brand-safe gate (`core.brand_safe.evaluate`).
  3. Insert remaining as Topic rows tagged `source=viewer_reply` with a
     boosted viral_score (viewers asking ⇒ proven demand).
  4. mark_used() in comment_topics.

Idempotent and safe to schedule frequently — empty input → no-op.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from config import settings
from core.db import db
from core.models import Topic, Video
from core.logger import logger
from core import comment_topics
from core.brand_safe import evaluate as brand_evaluate


MIN_DAYS_BETWEEN_RETRY = 14
SIMILARITY_THRESHOLD = 0.80
DEFAULT_BATCH = 5


def _is_too_similar(candidate: str, existing: list[str]) -> bool:
    c = (candidate or "").lower().strip()
    if not c:
        return True
    for e in existing:
        if not e:
            continue
        if SequenceMatcher(None, c, e.lower().strip()).ratio() >= SIMILARITY_THRESHOLD:
            return True
    return False


def _recent_topics(window_days: int = MIN_DAYS_BETWEEN_RETRY) -> list[str]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
    out: list[str] = []
    with db.get_session() as s:
        # Recent published topics (deduplicate against actual content).
        rows = (
            s.query(Video.topic)
            .filter(Video.created_at >= cutoff)
            .distinct()
            .all()
        )
        out.extend([r[0] for r in rows if r[0]])
        # And anything currently sitting in the Topic queue.
        q_rows = s.query(Topic.topic).all()
        out.extend([r[0] for r in q_rows if r[0]])
    return out


def feed_once(*, batch: int = DEFAULT_BATCH) -> int:
    """Pull from comment_topics → insert into Topic. Returns count inserted."""
    if not getattr(settings, "REPLY_TOPIC_FEED_ENABLED", True):
        return 0
    candidates: list[str] = []
    # ``peek_next()`` returns a dict ({"topic": ..., "source_comment_id": ..., ...})
    # or None — NOT a bare string. ``mark_used`` keys off ``source_comment_id``.
    # The pre-fix code treated the dict as a string, which triggered
    # ``'dict' object has no attribute 'lower'`` further down in
    # ``_is_too_similar`` and spammed the log 30+ times/day.
    seen_ids: set[str] = set()
    for _ in range(batch * 2):  # over-pull to allow filtering
        nxt = comment_topics.peek_next()
        if not nxt:
            break
        src_id = (nxt.get("source_comment_id") or "").strip()
        topic_text = (nxt.get("topic") or "").strip()
        # peek_next is non-destructive — without marking used we'd loop
        # forever on the same row. mark_used here, before any filtering,
        # is consistent with the original intent.
        if src_id and src_id not in seen_ids:
            comment_topics.mark_used(src_id)
            seen_ids.add(src_id)
        else:
            # No id to mark → bail out to avoid an infinite peek loop.
            break
        if topic_text:
            candidates.append(topic_text)
        if len(candidates) >= batch * 2:
            break
    if not candidates:
        return 0
    existing = _recent_topics()
    inserted = 0
    with db.get_session() as s:
        for cand in candidates:
            if inserted >= batch:
                break
            if _is_too_similar(cand, existing):
                logger.debug(f"reply_topic_feed: skip duplicate {cand!r}")
                continue
            br = brand_evaluate(cand)
            if not br["safe"]:
                logger.warning(
                    f"reply_topic_feed: skip unsafe candidate {cand!r} "
                    f"(score={br['score']})"
                )
                continue
            row = Topic(
                topic=cand[:255],
                category="viewer_reply",
                viral_score=0.75,    # viewer-demanded topics start with a boost
                trendiness=0.6,
                shareability=0.65,
                content_ideas=None,
            )
            try:
                s.add(row)
                existing.append(cand)
                inserted += 1
            except Exception as e:
                logger.warning(f"reply_topic_feed: insert failed for {cand!r} ({e})")
        try:
            s.commit()
        except Exception as e:
            logger.warning(f"reply_topic_feed: commit failed ({e})")
    if inserted:
        logger.info(f"reply_topic_feed: queued {inserted} viewer-asked topics")
    return inserted


__all__ = ["feed_once"]
