"""
Title quality rules: scoring, validation, and anti-pattern filtering.

Operates on candidate titles from ``metadata_generator`` to surface the
strongest CTR-optimized variant. Three axes:

1. **Banned-pattern filter** — regex gate that blocks templated openers
   ("Узнай, как...", "Вы не поверите", etc.) known to depress CTR.
2. **Keyword scoring** — titles containing high-weight keywords from
   ``topic_banlist.yaml`` get a CTR bonus when A/B-sorting.
3. **Structural checks** — concrete tool/tech mention, numbers/percentages,
   emoji cap (max 1), action verbs.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

import yaml

from core.logger import logger


# ── Banned openers ──
# Regex patterns that match the *start* of a title.  Titles matching any
# of these are marked as weak and can be filtered or down-ranked.
BANNED_STARTERS: list[re.Pattern] = [
    re.compile(r"^Узнай[,:]?\s", re.IGNORECASE),
    re.compile(r"^Узнайте[,:]?\s", re.IGNORECASE),
    re.compile(r"^Вы не поверите", re.IGNORECASE),
    re.compile(r"^Прямо сейчас", re.IGNORECASE),
    re.compile(r"^Невероятно[!,:]", re.IGNORECASE),
    re.compile(r"^Вот как\s", re.IGNORECASE),
    re.compile(r"^Смотри[,:]?\s", re.IGNORECASE),
]

# Titles that match these anywhere (not just start) are penalised.
WEAK_PATTERNS: list[re.Pattern] = [
    re.compile(r"Узнай(?:те)?, как", re.IGNORECASE),
    re.compile(r"прямо сейчас", re.IGNORECASE),
    re.compile(r"вы не поверите", re.IGNORECASE),
    re.compile(r"секреты?\s", re.IGNORECASE),  # overused "секрет"/"секреты"
]

# Positive signals
_HAS_NUMBER = re.compile(r"\d+")
_HAS_PERCENT = re.compile(r"\d+\s?%")
_HAS_TIME_FRAME = re.compile(r"за\s+\d+\s*(сек|мин|час|дн)", re.IGNORECASE)
_EMOJI_RE = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FA6F"
    "\U0001FA70-\U0001FAFF"
    "\U00002702-\U000027B0"
    "\U000024C2-\U0001F251"
    "]"
)

# Named tools/tech that boost CTR when present in a title.
_TECH_NAMES = {
    "python", "claude", "gpt", "chatgpt", "cursor", "sql", "git",
    "docker", "rust", "polars", "pandas", "openai", "anthropic",
    "gemini", "copilot", "mcp", "vscode", "vs code", "typescript",
    "javascript", "react", "fastapi", "postgres", "redis", "celery",
    "kubernetes", "k8s", "linux", "whisper", "stable diffusion",
}

# ── Keyword weight cache ──
_kw_weights: dict[str, float] | None = None


def _load_keyword_weights() -> dict[str, float]:
    """Load keyword weights from topic_banlist.yaml (cached)."""
    global _kw_weights
    if _kw_weights is not None:
        return _kw_weights
    path = Path(__file__).resolve().parent.parent / "data" / "topic_banlist.yaml"
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        _kw_weights = {k.lower(): float(v) for k, v in (data.get("weights") or {}).items()}
    except Exception as e:
        logger.debug(f"title_rules: could not load weights ({e})")
        _kw_weights = {}
    return _kw_weights


# ── Public API ──


def filter_banned_patterns(title: str) -> bool:
    """Return True if the title is CLEAN (passes filter), False if it
    matches a banned opener pattern and should be replaced."""
    for pat in BANNED_STARTERS:
        if pat.search(title):
            return False
    return True


def count_emojis(title: str) -> int:
    """Count the number of emoji clusters in the title."""
    return len(_EMOJI_RE.findall(title))


def has_tech_mention(title: str) -> bool:
    """Return True if the title mentions a known tool/technology."""
    lower = title.lower()
    return any(t in lower for t in _TECH_NAMES)


def score_title(title: str) -> float:
    """Return a CTR-score for the title (higher = better).

    Components:
      - Base score: 50.0
      - +15 if contains a number or percentage
      - +10 if contains a time frame ("за 30 сек")
      - +12 if mentions a named tech/tool
      - +keyword_weight_sum for matching high-weight keywords
      - -20 per matched weak pattern
      - -10 per excess emoji (over 1)
      - -25 if matches a banned starter
    """
    score = 50.0

    # Number / percentage / time frame
    if _HAS_NUMBER.search(title):
        score += 10.0
    if _HAS_PERCENT.search(title):
        score += 5.0  # stacks with number
    if _HAS_TIME_FRAME.search(title):
        score += 10.0

    # Tech mention
    if has_tech_mention(title):
        score += 12.0

    # Keyword weights
    weights = _load_keyword_weights()
    title_lower = title.lower()
    kw_bonus = 0.0
    for kw, w in weights.items():
        if kw in title_lower:
            kw_bonus += w * 0.05  # scale down: 477 * 0.05 ≈ 23.8
    score += min(kw_bonus, 40.0)  # cap at 40 points from keywords

    # Penalties
    for pat in WEAK_PATTERNS:
        if pat.search(title):
            score -= 20.0

    emojis = count_emojis(title)
    if emojis > 1:
        score -= 10.0 * (emojis - 1)

    if not filter_banned_patterns(title):
        score -= 25.0

    # Length penalty: too short or too long
    title_no_emoji = _EMOJI_RE.sub("", title).strip()
    if len(title_no_emoji) < 15:
        score -= 10.0
    elif len(title_no_emoji) > 65:
        score -= 5.0

    return round(max(0.0, score), 1)


def rank_titles(titles: Sequence[str]) -> list[tuple[str, float]]:
    """Score and rank titles descending by CTR-score."""
    scored = [(t, score_title(t)) for t in titles]
    scored.sort(key=lambda x: -x[1])
    return scored


def pick_best(titles: Sequence[str]) -> int:
    """Return the INDEX of the best title by CTR-score."""
    if not titles:
        return 0
    ranked = rank_titles(titles)
    best_title = ranked[0][0]
    for i, t in enumerate(titles):
        if t == best_title:
            return i
    return 0


def strip_excess_emojis(title: str, max_emojis: int = 1) -> str:
    """Remove emojis beyond ``max_emojis``, keeping the first N."""
    emojis = _EMOJI_RE.findall(title)
    if len(emojis) <= max_emojis:
        return title
    # Keep first max_emojis, remove the rest.
    kept = 0
    result = []
    for ch in title:
        if _EMOJI_RE.fullmatch(ch):
            if kept < max_emojis:
                result.append(ch)
                kept += 1
            # else: skip
        else:
            result.append(ch)
    return "".join(result).strip()
