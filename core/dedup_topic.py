"""
Topic deduplication gate (IC).

Pre-publish (and pre-script) check that refuses to spend LLM/TTS/render
budget on a topic that's too similar to something the channel already
published or has queued. Uses TF-IDF char-trigram cosine similarity from
`core.text_vec`.

Two thresholds:
  - `BLOCK_THRESHOLD` (default 0.85): hard reject, raises a permanent
    `RuntimeError` (smart_retry classifies as 'permanent').
  - `WARN_THRESHOLD` (default 0.70): logs a warning but lets it pass —
    operator can intervene.

The gate also exposes `find_duplicates(topic)` which returns the closest
matching past videos (with similarity scores) so the rejection log is
operator-actionable.

Differs from `reply_topic_feed`'s SequenceMatcher filter (used only for
queue dedup): TF-IDF handles synonyms / reordering / language quirks
where SequenceMatcher fails. Both gates run; this one is stricter.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from config import settings
from core.db import db
from core.models import Video, Topic, VideoStatus
from core.logger import logger
from core.text_vec import vectorise, cosine


DEFAULTS = {
    "block_threshold": 0.85,
    "warn_threshold": 0.70,
    "lookback_days": 90,
    "max_corpus": 500,
}


def _corpus(*, lookback_days: int, max_n: int) -> list[tuple[str, str, str]]:
    """Return [(source, ref, topic)] from published videos + queue."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    out: list[tuple[str, str, str]] = []
    with db.get_session() as s:
        rows = (
            s.query(Video.external_id, Video.topic)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .order_by(Video.published_at.desc())
            .limit(max_n)
            .all()
        )
        for ext, t in rows:
            if t:
                out.append(("published", str(ext or ""), str(t)))
        q_rows = s.query(Topic.id, Topic.topic).order_by(Topic.id.desc()).limit(max_n).all()
        for tid, t in q_rows:
            if t:
                out.append(("queued", f"topic_{tid}", str(t)))
    return out


def find_duplicates(
    candidate: str, *, top_k: int = 3, lookback_days: int | None = None,
    max_corpus: int | None = None,
) -> list[dict]:
    """Return top-K most similar past topics with scores."""
    cv = vectorise(candidate)
    if not cv:
        return []
    corpus = _corpus(
        lookback_days=int(lookback_days or DEFAULTS["lookback_days"]),
        max_n=int(max_corpus or DEFAULTS["max_corpus"]),
    )
    scored: list[dict] = []
    for src, ref, t in corpus:
        s = cosine(cv, vectorise(t))
        if s > 0:
            scored.append({"source": src, "ref": ref, "topic": t, "sim": round(s, 4)})
    scored.sort(key=lambda r: r["sim"], reverse=True)
    return scored[:top_k]


def evaluate(candidate: str) -> dict:
    """Return verdict dict {decision, top_match, threshold} without raising."""
    block = float(getattr(settings, "DEDUP_BLOCK_THRESHOLD", DEFAULTS["block_threshold"]))
    warn = float(getattr(settings, "DEDUP_WARN_THRESHOLD", DEFAULTS["warn_threshold"]))
    matches = find_duplicates(candidate, top_k=3)
    top = matches[0] if matches else None
    sim = top["sim"] if top else 0.0
    if sim >= block:
        decision = "block"
    elif sim >= warn:
        decision = "warn"
    else:
        decision = "ok"
    return {
        "decision": decision,
        "top_match": top,
        "matches": matches,
        "block_threshold": block,
        "warn_threshold": warn,
        "candidate": candidate,
    }


def check_or_raise(candidate: str) -> dict:
    """Pipeline gate. Raises if `decision == 'block'`."""
    if not getattr(settings, "DEDUP_TOPIC_ENABLED", True):
        return {"decision": "ok", "candidate": candidate}
    verdict = evaluate(candidate)
    if verdict["decision"] == "block":
        top = verdict["top_match"]
        msg = (
            f"dedup_topic blocked: {top['sim']*100:.0f}% similar to "
            f"{top['source']} {top['ref']!r} ({top['topic'][:60]!r})"
        )
        logger.warning(msg)
        raise RuntimeError(msg)
    if verdict["decision"] == "warn":
        top = verdict["top_match"]
        logger.warning(
            f"dedup_topic warn: {top['sim']*100:.0f}% similar to "
            f"{top['source']} {top['ref']!r}"
        )
    return verdict


__all__ = ["evaluate", "check_or_raise", "find_duplicates"]
