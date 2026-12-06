"""
Topic Queue for AI Shorts Factory
Picks next unused topic from prompts/topics_queue.yaml
"""

import yaml
from typing import Any
from config import settings
from core.db import db
from core.models import Video
from core.logger import logger


class TopicQueue:
    """Provides next topic for automated generation"""

    def __init__(self):
        self.path = settings.PROMPTS_DIR / "topics_queue.yaml"

    def _load(self) -> list:
        if not self.path.exists():
            logger.warning(f"Topics queue not found: {self.path}")
            return []
        with open(self.path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data.get("topics", [])

    def get_next(self, *, exclude: set[str] | None = None) -> dict[str, Any] | None:
        """Return next topic that hasn't been used yet, or oldest used.

        ``exclude``: topic strings the caller has already seen and rejected
        in the current scheduling tick (e.g. dropped by niche_filter or by
        the LLM topic_judge). Without this guard, the scheduler retries
        ``get_next()`` in a loop and we'd hand out the same off-niche topic
        on every iteration, burning the retry budget on identical work.
        """
        topics = self._load()
        if not topics:
            return None

        from core.topic_dedup import is_duplicate

        with db.get_session() as session:
            used_list = [v.topic for v in session.query(Video.topic).all() if v.topic]
        used = set(used_list)
        skip_now = exclude or set()

        # Prefer fresh topics (not used exactly AND not semantically similar)
        for t in topics:
            if t["topic"] in used:
                continue
            if t["topic"] in skip_now:
                continue
            dup, match, sim = is_duplicate(t["topic"], used_list)
            if dup:
                logger.info(
                    f"topic_queue: '{t['topic'][:50]}' ~ '{match[:50]}' "
                    f"(sim={sim:.2f}); skip"
                )
                continue
            logger.info(f"Picked fresh topic: {t['topic']}")
            return t

        # Fallback: rotate through topics by oldest video. ``exclude`` must
        # be honoured here too — the scheduler's retry loop relies on it
        # to drain the queue, so once every topic has been rejected this
        # tick we must return None instead of recycling Topic A again.
        with db.get_session() as session:
            oldest = (
                session.query(Video)
                .order_by(Video.created_at.asc())
                .first()
            )
            if oldest:
                for t in topics:
                    if t["topic"] in skip_now:
                        continue
                    if t["topic"] == oldest.topic:
                        logger.info(f"Recycling topic: {t['topic']}")
                        return t

        for t in topics:
            if t["topic"] not in skip_now:
                return t
        return None

    def peek_next(self, exclude_topic: str = "", seed: int = 0) -> dict[str, Any] | None:
        """Return a fresh topic for the outro "Дальше: …" teaser.

        Used by the renderer to advertise an upcoming topic ON the
        outgoing short. Two important properties:

        - ``exclude_topic`` keeps the teaser from advertising the very
          topic currently being rendered (would look broken — viewer
          swipes up expecting the teased topic and lands on it again).
        - ``seed`` (typically ``video.id``) deterministically rotates
          across the available fresh topics so consecutive videos
          show DIFFERENT teasers. Without it ``peek_next`` always
          returned ``fresh[1]``, so every video rendered while topic
          X sat in slot 1 of the queue used X as its teaser — the
          same teaser appeared on dozens of videos in a row, which is
          exactly what the user reported ("надпись всегда повторяется
          везде"). Seeded indexing fixes that without any randomness
          (reproducible, easy to test).
        """
        topics = self._load()
        if not topics:
            return None
        with db.get_session() as session:
            used = {v.topic for v in session.query(Video.topic).all()}
        fresh = [t for t in topics if t["topic"] not in used and t["topic"] != exclude_topic]
        if not fresh:
            return None
        if len(fresh) == 1:
            return fresh[0]
        # Rotate across fresh candidates using a stable seed. ``seed``
        # is typically the rendering video's primary key, so the same
        # video always picks the same teaser (idempotent re-renders)
        # but adjacent videos pick different ones.
        idx = abs(int(seed)) % len(fresh)
        return fresh[idx]


topic_queue = TopicQueue()
