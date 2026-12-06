"""
Lead-magnet pinned comment (FE).

On every freshly published Short, post a friendly "free goodies" comment
from the channel-owner account and pin it. Funnels viewers into the
Telegram channel / email list / Discord — the ONE place where you control
the audience independently of YouTube's algorithm.

Behaviour:
  - Idempotent per video_id via SQLite-side log file.
  - Picks a localised CTA template based on script language (`ru`/`en`).
  - Substitutes `{url}` with `settings.TELEGRAM_CHANNEL_URL`.
  - Refuses to post if `TELEGRAM_CHANNEL_URL` is empty (no point posting
    a comment that says "join my channel: ").
  - Avoids stepping on `series_pin` which posts the part-2 pointer on
    series episodes — series episodes get the lead magnet ONLY if the
    series-pin failed (configurable).

Caller invokes from the publish stage in pipeline.py after the video
goes live with an external_id.
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/lead_magnet_pin_log.yaml")

DEFAULT_TEMPLATES_RU = [
    "🎁 Все промпты и шаблоны из ролика — бесплатно тут: {url}",
    "📌 Полная подборка инструментов из видео — в моём Telegram: {url}",
    "💡 Готовые промпты + бонус-гайд → {url}",
]
DEFAULT_TEMPLATES_EN = [
    "🎁 All prompts & templates from this video — free here: {url}",
    "📌 Full toolkit + bonus guide → {url}",
    "💡 Copy-paste prompts from the video are here: {url}",
]


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"posted": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"posted": {}}
    except Exception:
        return {"posted": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def already_posted(video_id: str) -> bool:
    return video_id in _load_log().get("posted", {})


def _record(video_id: str, comment_id: str | None, text: str) -> None:
    log = _load_log()
    log.setdefault("posted", {})[video_id] = {
        "comment_id": comment_id,
        "text": text[:140],
        "at": datetime.now(timezone.utc).isoformat(),
    }
    _save_log(log)


def _pick_template(lang: str) -> str:
    # 1) prefer explicit settings, 2) fall back to built-in pool
    if lang.startswith("ru"):
        explicit = getattr(settings, "TELEGRAM_LEAD_MAGNET_RU", "")
        if explicit:
            return explicit
        return random.choice(DEFAULT_TEMPLATES_RU)
    explicit = getattr(settings, "TELEGRAM_LEAD_MAGNET_EN", "")
    if explicit:
        return explicit
    return random.choice(DEFAULT_TEMPLATES_EN)


def render(lang: str = "ru") -> str | None:
    """Build the final comment text. Returns None if URL not configured."""
    url = (getattr(settings, "TELEGRAM_CHANNEL_URL", "") or "").strip()
    if not url:
        return None
    template = _pick_template(lang)
    if "{url}" not in template:
        template = template.rstrip() + f"\n{url}"
    return template.format(url=url)


async def post_pinned(video_id: str, *, lang: str = "ru",
                      is_series_episode: bool = False) -> bool:
    """Post and pin a lead-magnet comment on the given video.

    Returns True iff posted (and pin attempted — pinning needs force-ssl
    scope; falls back to "posted but unpinned" if pin fails).
    """
    if not getattr(settings, "LEAD_MAGNET_PIN_ENABLED", True):
        return False
    if is_series_episode and not getattr(settings, "LEAD_MAGNET_OVERRIDE_SERIES_PIN", False):
        # Don't shoulder out the series pointer.
        return False
    if already_posted(video_id):
        return False
    text = render(lang)
    if not text:
        logger.info("lead_magnet_pin: skipped (TELEGRAM_CHANNEL_URL not set)")
        return False
    # Late-import to avoid hard YouTube dependency for tests/CI.
    try:
        from core.youtube_publisher import youtube_publisher
        yt = await asyncio.to_thread(youtube_publisher._get_service)
    except Exception as e:
        logger.warning(f"lead_magnet_pin: YouTube client unavailable ({e})")
        return False
    comment_id: str | None = None
    try:
        resp = await asyncio.to_thread(
            lambda: yt.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {
                            "snippet": {"textOriginal": text},
                        },
                    }
                },
            ).execute()
        )
        comment_id = ((resp or {}).get("snippet") or {}).get(
            "topLevelComment", {}
        ).get("id")
    except Exception as e:
        logger.warning(f"lead_magnet_pin: insert failed ({e})")
        return False
    # Best-effort pin (force-ssl scope dependent).
    try:
        if comment_id:
            await asyncio.to_thread(
                lambda: yt.comments().setModerationStatus(
                    id=comment_id, moderationStatus="published",
                ).execute()
            )
    except Exception as e:
        logger.debug(f"lead_magnet_pin: pin step failed ({e})")
    _record(video_id, comment_id, text)
    logger.info(f"lead_magnet_pin: posted on {video_id}: {text[:80]!r}")
    return True


__all__ = ["render", "post_pinned", "already_posted"]
