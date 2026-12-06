"""
Niche-keyword gate for incoming topic candidates.

The pipeline used to apply NICHE_KEYWORDS only when picking trending titles
(`trends_source._niche_keywords`). Topics from other sources — comment
mining, reply-to-viral, even the curated YAML queue — bypassed the gate, so
off-niche drift slipped through (e.g. an AI/dev channel publishing a video
about a 19th-century field marshal).

This module centralizes the check. Used by `scheduler._pick_topic.vetted()`
to refuse off-niche candidates before they consume LLM/TTS quota.

Behaviour:
  - Empty `NICHE_KEYWORDS` -> always passes (no niche configured).
  - `NICHE_STRICT_MODE=False` -> only logs mismatches, never rejects.
  - Otherwise rejects topics whose lower-cased text contains zero
    configured keywords (substring match — handles morphology like
    "программ" matching "программирование", "программист").
"""
from __future__ import annotations

from config import settings
from core.logger import logger


def get_keywords() -> list[str]:
    """Parse NICHE_KEYWORDS env into a normalized list. Empty list = disabled."""
    raw = (getattr(settings, "NICHE_KEYWORDS", "") or "").strip().lower()
    if not raw:
        return []
    return [k.strip() for k in raw.split(",") if k.strip()]


def matches_niche(topic: str) -> bool:
    """True iff `topic` mentions any configured niche keyword.

    When no keywords are configured this is permissive (returns True) so
    legacy callers don't accidentally start rejecting everything when the
    operator hasn't set up niche binding yet.
    """
    if not topic:
        return False
    kws = get_keywords()
    if not kws:
        return True
    text = topic.lower()
    return any(k in text for k in kws)


def is_strict() -> bool:
    """Whether off-niche topics should be rejected (vs only logged)."""
    return bool(getattr(settings, "NICHE_STRICT_MODE", True))


def gate(topic: str, *, source: str = "?") -> bool:
    """Return True if topic is allowed; log+drop when strict mode rejects.

    `source` is just a tag for diagnostics ('comment-topic', 'queue', etc).
    """
    if not topic:
        return False
    kws = get_keywords()
    if not kws:
        return True
    if matches_niche(topic):
        return True
    if is_strict():
        logger.info(f"niche_filter: dropped {source} (off-niche): {topic[:80]!r}")
        return False
    logger.warning(f"niche_filter: off-niche {source} ALLOWED (strict=False): {topic[:80]!r}")
    return True
