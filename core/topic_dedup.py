"""
Semantic dedup for topics: avoid generating videos on near-duplicate themes.

Approach: token-overlap (Jaccard) on normalised words after stripping
Russian/English stopwords and minimal stemming. Fast, no API calls, no deps.

Two videos are considered duplicates when their token sets overlap >= THRESHOLD.

Tunable via settings:
    TOPIC_DEDUP_THRESHOLD (default 0.45) — higher = stricter
    TOPIC_DEDUP_WINDOW    (default 200)  — how many recent topics to compare against
"""
from __future__ import annotations

import re
from typing import Iterable

from config import settings
from core.db import db
from core.models import Video
from core.logger import logger


_STOPWORDS = {
    # Russian
    "и", "в", "во", "не", "что", "он", "она", "оно", "они", "на", "я", "с", "со", "как",
    "а", "то", "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще", "нет", "о",
    "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли", "если", "уже", "или",
    "ни", "быть", "был", "него", "до", "вас", "нибудь", "опять", "уж", "вам", "ведь",
    "там", "потом", "себя", "ничего", "ей", "может", "они", "тут", "где", "есть", "надо",
    "ней", "для", "мы", "тебя", "их", "чем", "была", "сам", "чтоб", "без", "будто",
    "чего", "раз", "тоже", "себе", "под", "будет", "ж", "тогда", "кто", "этот", "того",
    "потому", "этого", "какой", "совсем", "ним", "здесь", "этом", "один", "почти",
    "мой", "тем", "чтобы", "нее", "сейчас", "были", "куда", "зачем", "всех", "никогда",
    "можно", "при", "наконец", "два", "об", "другой", "хоть", "после", "над", "больше",
    "тот", "через", "эти", "нас", "про", "всего", "них", "какая", "много", "разве",
    "три", "эту", "моя", "впрочем", "хорошо", "свою", "этой", "перед", "иногда",
    "лучше", "чуть", "том", "нельзя", "такой", "им", "более", "всегда", "конечно",
    "всю", "между", "это", "эта", "этими", "своих", "своё", "также", "этих",
    # English
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "have", "has",
    "had", "do", "does", "did", "and", "but", "or", "for", "of", "to", "in", "on", "at",
    "by", "with", "from", "as", "this", "that", "these", "those", "it", "its", "if",
    "then", "than", "so", "you", "your", "we", "our", "they", "their", "i", "my",
    "what", "who", "how", "why", "when", "where", "which", "not", "no", "yes", "all",
    "any", "some", "such", "can", "will", "just", "more", "most", "very", "too", "into",
    "about", "vs", "via", "use", "using", "make", "made", "get", "got", "new", "old",
    "best", "worst",
}

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+", re.UNICODE)


def _normalize(text: str) -> set[str]:
    """Lowercase, split on word boundaries, strip stopwords, soft-stem (chop tails)."""
    if not text:
        return set()
    tokens = _WORD_RE.findall(text.lower())
    out: set[str] = set()
    for t in tokens:
        if len(t) < 3 or t in _STOPWORDS:
            continue
        # Crude stemming: drop common Russian noun/verb endings.
        # This collapses 'код' / 'кода' / 'коды' / 'коде' to the same root.
        for suf in (
            "ование", "ования", "иться", "ться", "ыми", "ого", "его", "ому", "ему",
            "ями", "ями", "ами", "ями", "ах", "ях", "ов", "ев", "ей", "ой", "ий", "ый",
            "ая", "яя", "ое", "ее", "ие", "ые", "ть", "ит", "ат", "ят", "ет", "ут",
            "ют", "ал", "ил", "ел", "ла", "ло", "ли", "ы", "и", "а", "я", "о", "е",
            "у", "ю",
        ):
            if t.endswith(suf) and len(t) - len(suf) >= 4:
                t = t[: -len(suf)]
                break
        out.add(t)
    return out


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _containment(a: set[str], b: set[str]) -> float:
    """|A ∩ B| / min(|A|, |B|) — high when one is a subset of the other."""
    if not a or not b:
        return 0.0
    inter = len(a & b)
    smaller = min(len(a), len(b))
    return inter / smaller if smaller else 0.0


def _similarity(a: set[str], b: set[str]) -> float:
    """Combined score: take the max of Jaccard and 0.7 * containment.
    Containment catches 'Async в Python: реальная скорость' vs longer titles
    where Jaccard is diluted by extra words."""
    j = _jaccard(a, b)
    c = _containment(a, b)
    # Containment is more lenient, so scale it down a bit.
    return max(j, 0.7 * c)


def _threshold() -> float:
    try:
        return float(getattr(settings, "TOPIC_DEDUP_THRESHOLD", 0.45))
    except Exception:
        return 0.45


def _window() -> int:
    try:
        return int(getattr(settings, "TOPIC_DEDUP_WINDOW", 200))
    except Exception:
        return 200


def is_duplicate(topic: str, existing_topics: Iterable[str] | None = None) -> tuple[bool, str, float]:
    """Return (is_dup, matched_topic, similarity) for the given candidate.

    If `existing_topics` is None we pull the last N from the DB.
    """
    if not topic:
        return False, "", 0.0

    cand = _normalize(topic)
    if not cand:
        return False, "", 0.0

    if existing_topics is None:
        with db.get_session() as session:
            rows = (
                session.query(Video.topic)
                .order_by(Video.id.desc())
                .limit(_window())
                .all()
            )
            existing_topics = [r[0] for r in rows if r and r[0]]

    thr = _threshold()
    best_topic, best_sim = "", 0.0
    for t in existing_topics:
        if not t or t == topic:
            # Exact match → instant duplicate.
            if t == topic:
                return True, t, 1.0
            continue
        sim = _similarity(cand, _normalize(t))
        if sim > best_sim:
            best_sim = sim
            best_topic = t
    return best_sim >= thr, best_topic, best_sim


def filter_duplicates(candidates: list[str]) -> list[str]:
    """Return only candidates that are not near-duplicates of past videos
    or of earlier candidates in the same batch."""
    if not candidates:
        return []
    with db.get_session() as session:
        rows = (
            session.query(Video.topic)
            .order_by(Video.id.desc())
            .limit(_window())
            .all()
        )
        existing = [r[0] for r in rows if r and r[0]]

    kept: list[str] = []
    pool = list(existing)
    for c in candidates:
        is_dup, match, sim = is_duplicate(c, pool)
        if is_dup:
            logger.info(f"topic_dedup: '{c[:50]}' ~ '{match[:50]}' (sim={sim:.2f}); skipped")
            continue
        kept.append(c)
        pool.append(c)  # prevent two near-duplicate candidates from being kept together
    return kept
