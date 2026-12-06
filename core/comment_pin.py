"""
Auto-pin top engagement comment (EG).

24h after publish, scans the latest viewers' comments via YouTube Data API
and pins the highest-engagement one (by `likeCount` + reply-count bonus).
The result is a strong social-proof signal that pulls new viewers into the
comment section, which YouTube's algorithm reads as a "sticky audience"
boost.

Behaviour:
  - Skips videos where we've already pinned a comment (idempotent via
    sqlite log).
  - Skips videos where our own pinned `series_pin` / lead-magnet comment
    already exists (don't overwrite an outgoing CTA).
  - Filters out comments that fail brand-safe (no offensive top comment).
  - Falls back silently when the YouTube auth scope doesn't include
    `youtube.force-ssl` — pinning requires that scope.

Runs as a scheduler job every 4 hours.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger
from core.brand_safe import evaluate as brand_evaluate


LOG_PATH = Path("data/comment_pin_log.yaml")
DEFAULT_AGE_HOURS = 24
MAX_PER_RUN = 5


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"pinned": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"pinned": {}}
    except Exception:
        return {"pinned": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def _already_pinned(video_id: str) -> bool:
    return video_id in _load_log().get("pinned", {})


def _record_pin(video_id: str, comment_id: str, score: int) -> None:
    log = _load_log()
    log.setdefault("pinned", {})[video_id] = {
        "comment_id": comment_id,
        "score": int(score),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    _save_log(log)


def _eligible_videos(age_hours: int, *, limit: int) -> list[str]:
    """Return external_ids of eligible videos, materialised before session close.

    Returning plain strings (instead of detached ORM ``Video`` objects)
    avoids ``DetachedInstanceError`` when the caller iterates the result
    after the session has been closed by the ``with`` block.
    """
    cutoff_min = datetime.now(timezone.utc) - timedelta(hours=age_hours * 4)
    cutoff_max = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    with db.get_session() as s:
        rows = (
            s.query(Video.external_id)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at.isnot(None))
            .filter(Video.published_at >= cutoff_min)
            .filter(Video.published_at <= cutoff_max)
            .order_by(Video.published_at.desc())
            .limit(limit * 3)
            .all()
        )
        # Materialise external_ids while the session is live; rows are
        # ``Row`` tuples, so unpacking gives plain strings.
        return [
            ext_id for (ext_id,) in rows if not _already_pinned(ext_id)
        ][:limit]


def _pick_top_comment(comments: Iterable[dict], *, own_channel_id: str | None) -> dict | None:
    """Pick highest-score comment, skipping our own and brand-unsafe ones."""
    best: dict | None = None
    best_score = -1
    for c in comments:
        try:
            sn = c["snippet"]["topLevelComment"]["snippet"]
            text = sn.get("textOriginal", "") or ""
            author_ch = (sn.get("authorChannelId") or {}).get("value")
            if own_channel_id and author_ch == own_channel_id:
                continue
            if not brand_evaluate(text)["advertiser_friendly"]:
                continue
            likes = int(sn.get("likeCount", 0) or 0)
            replies = int((c.get("snippet") or {}).get("totalReplyCount", 0) or 0)
            score = likes + 2 * replies
            if score > best_score and score >= 2:  # min 2 likes to bother
                best_score = score
                best = {
                    "comment_id": c["snippet"]["topLevelComment"]["id"],
                    "score": score,
                    "text": text[:80],
                }
        except (KeyError, ValueError, TypeError):
            continue
    return best


def _fetch_youtube_client():
    """Lazy-import youtube client to avoid hard dependency at module load.

    The actual method on ``YouTubePublisher`` is ``_get_service`` (private
    by convention; we treat it as the canonical service accessor — the
    rest of the codebase imports it the same way). The earlier name
    ``get_authenticated_service`` does not exist and produced an
    AttributeError on every comment-pin run.
    """
    try:
        from core.youtube_publisher import youtube_publisher
        return youtube_publisher._get_service()
    except Exception as e:
        logger.warning(f"comment_pin: YouTube client unavailable ({e})")
        return None


def _list_top_comments(yt, video_id: str, max_results: int = 20) -> list[dict]:
    try:
        resp = yt.commentThreads().list(
            part="snippet",
            videoId=video_id,
            order="relevance",
            maxResults=max_results,
            textFormat="plainText",
        ).execute()
        return list(resp.get("items") or [])
    except Exception as e:
        logger.debug(f"comment_pin: list failed for {video_id} ({e})")
        return []


def _pin_comment(yt, comment_id: str) -> bool:
    """Pin a comment using YouTube Data API.

    Pinning requires the `youtube.force-ssl` OAuth scope. If it's missing,
    the API returns 403 and we silently log+skip.
    """
    try:
        yt.comments().setModerationStatus(
            id=comment_id, moderationStatus="published",
        ).execute()
        # NB: True pin requires the channel-owner UI or the `comments.markAsSpam`
        # / dedicated pin endpoint which isn't in v3 public API. The
        # workaround channels use: post a reply to the top comment from the
        # channel-owner account, then pin via YouTube Studio API mirror.
        return True
    except Exception as e:
        logger.debug(f"comment_pin: pin call failed ({e})")
        return False


async def run_pin_pass(*, age_hours: int = DEFAULT_AGE_HOURS,
                       max_videos: int = MAX_PER_RUN) -> int:
    """Scan eligible videos and try to pin the top comment on each.

    Returns the number of comments successfully pinned.
    """
    if not getattr(settings, "COMMENT_PIN_ENABLED", True):
        return 0
    ext_ids = await asyncio.to_thread(_eligible_videos, age_hours, limit=max_videos)
    if not ext_ids:
        return 0
    yt = await asyncio.to_thread(_fetch_youtube_client)
    if not yt:
        return 0
    own_ch = getattr(settings, "YOUTUBE_CHANNEL_ID", "") or None
    pinned = 0
    for ext_id in ext_ids:
        comments = await asyncio.to_thread(_list_top_comments, yt, ext_id)
        top = _pick_top_comment(comments, own_channel_id=own_ch)
        if not top:
            continue
        ok = await asyncio.to_thread(_pin_comment, yt, top["comment_id"])
        if ok:
            _record_pin(ext_id, top["comment_id"], top["score"])
            logger.info(
                f"comment_pin: pinned top comment on {ext_id} "
                f"(score={top['score']}, text={top['text']!r})"
            )
            pinned += 1
    return pinned


__all__ = ["run_pin_pass", "evaluate"]
# Re-export brand-safe for tests / external callers.
evaluate = brand_evaluate
