"""
Reply-to-viral topic mining.

YouTube's Shorts algorithm aggressively cross-promotes videos with similar
topic/wording to recent virals. By detecting top-performing competitor Shorts
in our niche and generating "reply/continuation" topics that ride the same
audience signal, we get a measurable algorithmic boost — the system shows our
reply to the same viewers who just watched the original.

We deliberately do NOT clone the content, only the audience signal: the LLM
re-frames the original's hook into something genuinely complementary
("Тоже думаешь так?", "Что они забыли сказать", "5 фактов, которых нет в...",
etc.).

Storage: `data/reply_topics.json`. The scheduler's topic picker consumes
from here with a configurable probability.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from core.llm_service import llm_service
from core.logger import logger


STORE = settings.PROJECT_ROOT / "data" / "reply_topics.json"

# Knobs — purposely conservative to avoid spammy reply farms.
MIN_VIRAL_VIEWS = 100_000        # only ride genuinely viral originals
MAX_AGE_DAYS = 7                 # the audience signal decays fast
MAX_NEW_PER_RUN = 4              # cap so the queue doesn't balloon
DEDUP_SIMILARITY_THRESHOLD = 0.80


def _load() -> dict:
    if not STORE.exists():
        return {"topics": []}
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        return {"topics": []}


def _save(data: dict) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


_REPLY_SYS = (
    "Ты создаёшь темы для русскоязычных YouTube Shorts, которые работают как "
    "ОТВЕТ или ПРОДОЛЖЕНИЕ к виральному видео конкурента. Цель — попасть в ту "
    "же рекомендательную ленту, что и оригинал.\n"
    "Правила:\n"
    "  - Тема должна быть НОВЫМ ракурсом на ту же проблему/нишу, а не "
    "пересказом. Дай конкретику, цифру, контрапункт, дополнение.\n"
    "  - До 80 символов. Без знаков вопроса в конце. Без эмодзи.\n"
    "  - НЕ упоминай канал-источник.\n"
    "  - Начинай с конкретики или числа.\n"
    "Верни ТОЛЬКО строку темы, без кавычек и пояснений."
)


async def _reframe_title(orig_title: str) -> str:
    try:
        out = await llm_service.generate(orig_title[:200], _REPLY_SYS)
        out = (out or "").strip().strip('"\'').splitlines()[0]
        out = re.sub(r"[?!]+$", "", out).strip()
        return out[:80]
    except Exception as e:
        logger.debug(f"reply_mining: LLM reframe failed: {e}")
        return ""


def _is_our_channel(channel_name: str) -> bool:
    handle = (getattr(settings, "CHANNEL_HANDLE", "") or "").strip().lstrip("@").lower()
    return bool(handle and handle in (channel_name or "").lower())


async def mine_reply_topics() -> int:
    """Scan recent viral Shorts in our niche; emit reply-topic candidates."""
    try:
        from core.youtube_trends import fetch_trending_shorts
    except Exception as e:
        logger.debug(f"reply_mining: trending fetch unavailable ({e})")
        return 0

    region = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").upper()
    region_code = "RU" if region == "RU" else "US"
    try:
        videos = fetch_trending_shorts(region=region_code, max_results=40, days=MAX_AGE_DAYS)
    except Exception as e:
        logger.warning(f"reply_mining: fetch_trending_shorts failed: {e}")
        return 0
    if not videos:
        return 0

    # Filter to genuine virals not from us.
    candidates = [
        v for v in videos
        if int(v.get("views", 0)) >= MIN_VIRAL_VIEWS
        and not _is_our_channel(v.get("channel", ""))
        and v.get("title")
    ]
    candidates.sort(key=lambda v: int(v.get("views", 0)), reverse=True)

    store = _load()
    existing_origs = {t.get("source_video_id") for t in store["topics"]}
    new_added = 0

    # Pull dedup helper for semantic dedup against our own published topics.
    try:
        from core.topic_dedup import is_duplicate
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            published = [v.topic for v in s.query(Video.topic).all() if v.topic]
    except Exception:
        is_duplicate = None
        published = []

    for v in candidates:
        if new_added >= MAX_NEW_PER_RUN:
            break
        vid = v.get("video_id", "")
        if not vid or vid in existing_origs:
            continue
        topic = await _reframe_title(v["title"])
        if not topic or len(topic) < 8:
            continue
        if is_duplicate:
            try:
                dup, match, sim = is_duplicate(topic, published)
                if dup:
                    logger.debug(f"reply_mining: '{topic[:50]}' ~ '{match[:50]}' (sim={sim:.2f}); skip")
                    continue
            except Exception:
                pass

        store["topics"].append({
            "topic": topic,
            "source_video_id": vid,
            "source_title": v["title"][:200],
            "source_views": int(v.get("views", 0)),
            "source_channel": v.get("channel", ""),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "used": False,
        })
        existing_origs.add(vid)
        new_added += 1
        logger.info(
            f"reply_mining: '{topic[:60]}' "
            f"(from viral {v.get('views', 0):,} views)"
        )

    if new_added:
        _save(store)
    logger.info(f"reply_mining: added {new_added} new reply-topics "
                f"(queue: {len(store['topics'])})")
    return new_added


def consume() -> dict | None:
    """Pop the freshest unused reply-topic as a generation-config dict."""
    store = _load()
    # Most recent first (top of feed).
    for t in reversed(store["topics"]):
        if not t.get("used"):
            t["used"] = True
            t["used_at"] = datetime.now(timezone.utc).isoformat()
            _save(store)
            return {
                "topic": t["topic"],
                "format_type": "educational",
                "source": "reply_to_viral",
                "source_video_id": t.get("source_video_id"),
            }
    return None
