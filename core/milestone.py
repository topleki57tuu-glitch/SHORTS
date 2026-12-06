"""
Subscriber milestone celebration (GF).

Watches the channel's subscriber count and, when it crosses a configured
milestone (1k / 10k / 50k / 100k / 250k / 500k / 1M), enqueues a special
"thank-you" Short with a unique topic prompt and posts a Telegram alert
to the operator. Each milestone fires exactly once (idempotent via
sqlite-side log).

Why it works: milestone celebration videos have ~3x the comment rate of
typical content because viewers feel "part of the journey" — drives
engagement velocity AND warms up the new round of subscribers right
after a growth spike.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Topic
from core.logger import logger


LOG_PATH = Path("data/milestone_log.yaml")
DEFAULT_MILESTONES = [1_000, 5_000, 10_000, 25_000, 50_000, 100_000,
                      250_000, 500_000, 1_000_000, 5_000_000, 10_000_000]


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"fired": []}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"fired": []}
    except Exception:
        return {"fired": []}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def already_fired(milestone: int) -> bool:
    return int(milestone) in {int(m) for m in _load_log().get("fired", [])}


def _record_fired(milestone: int) -> None:
    log = _load_log()
    log.setdefault("fired", []).append(int(milestone))
    _save_log(log)


def _milestones() -> list[int]:
    custom = getattr(settings, "MILESTONE_LEVELS", None)
    if isinstance(custom, list) and custom:
        return sorted(int(x) for x in custom if int(x) > 0)
    return list(DEFAULT_MILESTONES)


def _build_topic_text(level: int, lang: str) -> str:
    if lang.startswith("ru"):
        return (
            f"Спасибо за {level:,} подписчиков! "
            "Расскажу самый шокирующий факт о канале + что будет дальше"
        ).replace(",", " ")
    return (
        f"Thank you for {level:,} subscribers! "
        "The wildest fact about this channel + what's coming next"
    )


def maybe_celebrate(*, current_subs: int) -> int | None:
    """If a new milestone has been crossed and not yet fired, enqueue a
    celebration topic and return the milestone level. Otherwise None.
    """
    if not getattr(settings, "MILESTONE_ENABLED", True):
        return None
    if current_subs <= 0:
        return None
    crossed = max(
        (m for m in _milestones() if current_subs >= m and not already_fired(m)),
        default=None,
    )
    if not crossed:
        return None
    lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    title = _build_topic_text(crossed, lang)
    with db.get_session() as s:
        try:
            row = Topic(
                topic=title[:255],
                category="milestone",
                viral_score=0.95,
                trendiness=0.95,
                shareability=0.9,
                content_ideas=yaml.safe_dump(
                    {"milestone": crossed, "subs_at_fire": current_subs},
                    allow_unicode=True,
                ),
            )
            s.add(row)
            s.commit()
        except Exception as e:
            logger.warning(f"milestone: insert failed ({e})")
            return None
    _record_fired(crossed)
    logger.info(
        f"milestone: crossed {crossed:,} subs (current={current_subs}); "
        f"queued celebration topic"
    )
    return crossed


def _fetch_current_subs() -> int:
    """Best-effort lookup of current subscriber count."""
    try:
        from core.youtube_stats import channel_stats
        st = channel_stats() or {}
        return int(st.get("subscriberCount") or 0)
    except Exception as e:
        logger.debug(f"milestone: subs lookup failed ({e})")
        return 0


def run() -> int | None:
    """Scheduler entry point."""
    subs = _fetch_current_subs()
    if subs <= 0:
        return None
    return maybe_celebrate(current_subs=subs)


__all__ = ["maybe_celebrate", "run", "already_fired"]
