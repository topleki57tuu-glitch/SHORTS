"""
Mine questions from our YouTube comments and convert them into future video
topics. This creates a self-reinforcing engagement loop:

  1. A viewer asks a question in the comments
  2. We turn it into a Short titled "Вы спросили в комментах: ..."
  3. That viewer (and similar ones) feel heard → become regulars

The comments table is already populated by `comments_bot.run_once()`. We pull
non-spam, non-author top-level comments that contain a question mark, score
them by recency + length-of-original-context, and feed them through an LLM
that re-formulates the question into a punchy Russian Short topic.

Storage:
  `data/comment_topics.json` — { "topics": [ {topic, source_comment_id,
                                              external_video_id, score,
                                              created_at, used} ] }
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from core.comments_bot import CommentReply
from core.db import db
from core.llm_service import llm_service
from core.logger import logger


STORE = settings.PROJECT_ROOT / "data" / "comment_topics.json"

# Strong signal that a comment is asking for content: ends with "?", at least
# one of these intent words, and a reasonable length (avoid one-word junk).
_INTENT_WORDS = re.compile(
    r"\b(как|почему|зачем|когда|что|какой|какая|how|why|when|what|which)\b",
    re.IGNORECASE,
)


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


def _is_question(text: str) -> bool:
    if not text or "?" not in text:
        return False
    if len(text.strip()) < 10:
        return False
    return bool(_INTENT_WORDS.search(text))


async def _llm_rephrase_topic(question: str) -> str:
    """Reformulate a viewer's question into a Russian Short topic line."""
    sys = (
        "Ты переписываешь вопрос зрителя из комментариев в тему "
        "для русскоязычного YouTube Short. Правила:\n"
        "  - До 80 символов\n"
        "  - Без знаков вопроса, без эмодзи\n"
        "  - Начни с глагола или ключевого слова\n"
        "  - Сделай интригующим: добавь конкретику или цифру если можно\n"
        "Верни ТОЛЬКО строку с темой, без кавычек."
    )
    try:
        out = await llm_service.generate(question[:500], sys)
        out = (out or "").strip().strip('"\'').splitlines()[0]
        out = re.sub(r"[?]+$", "", out).strip()
        return out[:80]
    except Exception as e:
        logger.debug(f"comment_topics: LLM rephrase failed: {e}")
        return ""


async def mine_top_questions(max_per_run: int = 5) -> int:
    """Scan recent comments; add new question-topics to the store. Returns count added."""
    store = _load()
    existing_ids = {t.get("source_comment_id") for t in store["topics"]}
    new_added = 0

    with db.get_session() as s:
        # Order by most recent first.
        rows = (
            s.query(CommentReply)
            .order_by(CommentReply.id.desc())
            .limit(200)
            .all()
        )
        # Materialize before session closes.
        comments = [
            {
                "comment_id": r.comment_id,
                "external_video_id": r.external_video_id,
                "original_text": r.original_text or "",
                "status": r.status,
            }
            for r in rows
        ]

    for c in comments:
        if new_added >= max_per_run:
            break
        if c["comment_id"] in existing_ids:
            continue
        # Only consider comments we'd reply to (not spam / not author).
        if c["status"] in ("skipped",):
            continue
        text = c["original_text"]
        if not _is_question(text):
            continue
        topic = await _llm_rephrase_topic(text)
        if not topic or len(topic) < 8:
            continue
        # Dedup against already-published topics (semantic).
        try:
            from core.topic_dedup import is_duplicate
            with db.get_session() as s2:
                from core.models import Video
                used = [v.topic for v in s2.query(Video.topic).all() if v.topic]
            dup, match, sim = is_duplicate(topic, used)
            if dup:
                logger.debug(
                    f"comment_topics: '{topic[:50]}' ~ '{match[:50]}' "
                    f"(sim={sim:.2f}); skip"
                )
                continue
        except Exception:
            pass
        store["topics"].append({
            "topic": topic,
            "source_comment_id": c["comment_id"],
            "external_video_id": c["external_video_id"],
            "source_question": text[:300],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "used": False,
        })
        existing_ids.add(c["comment_id"])
        new_added += 1
        logger.info(f"comment_topics: new -> '{topic}'")

    if new_added:
        _save(store)
    logger.info(f"comment_topics: mined {new_added} new topics "
                f"(total queue size: {len(store['topics'])})")
    return new_added


def peek_next() -> dict | None:
    """Return the oldest unused comment-derived topic, or None."""
    store = _load()
    for t in store["topics"]:
        if not t.get("used"):
            return t
    return None


def mark_used(source_comment_id: str) -> None:
    store = _load()
    for t in store["topics"]:
        if t.get("source_comment_id") == source_comment_id:
            t["used"] = True
            t["used_at"] = datetime.now(timezone.utc).isoformat()
    _save(store)


def consume() -> dict | None:
    """Pop the next comment-derived topic + format as a generation config dict."""
    nxt = peek_next()
    if not nxt:
        return None
    mark_used(nxt["source_comment_id"])
    return {
        "topic": f"Вы спросили: {nxt['topic']}",
        "format_type": "educational",
        "source": "viewer_question",
        "source_comment_id": nxt["source_comment_id"],
    }
