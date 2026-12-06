"""
Open Loop opener — pillar #3 of the 8-pillar retention framework.

The first 1-2 sentences must plant a curiosity gap that the rest of the
video resolves. If the LLM-produced script doesn't satisfy this, we
prepend a short loop opener picked from a pool, language-detected.

Detection signals (any one is sufficient → loop already present):
  - first sentence ends with "?"
  - first 2 sentences contain a loop marker phrase
    (RU: "сейчас расскажу", "в конце", "досмотри", "узнаешь", "вот что
    произошло", "почему так", "что случилось", "разберём" ...)
    (EN: "i'll show", "by the end", "watch this", "you'll see why" ...)

Pure regex/text logic — no LLM call. Cost ~0ms.
"""
from __future__ import annotations

import random
import re

from core.logger import logger


_LOOP_MARKERS_RU = (
    r"сейчас\s+расскажу",
    r"в\s+конце\b",
    r"досмотри(те)?\b",
    r"узна[её]шь",
    r"узнаете",
    r"вот\s+что\s+произошло",
    r"что\s+случилось",
    r"почему\s+так",
    r"я\s+покажу",
    r"разбер[её]м",
    r"расскажу\s+как",
    r"к\s+концу\b",
    r"не\s+пропусти",
)
_LOOP_MARKERS_EN = (
    r"i'?ll\s+show",
    r"by\s+the\s+end",
    r"watch\s+this",
    r"you'?ll\s+see\s+why",
    r"here'?s\s+what\s+happened",
    r"stick\s+around",
    r"what\s+happened\s+next",
)
_LOOP_RE = re.compile(
    "|".join(_LOOP_MARKERS_RU + _LOOP_MARKERS_EN),
    re.IGNORECASE | re.UNICODE,
)

OPENERS_RU = (
    "Сейчас расскажу почему — досмотри до конца.",
    "К концу видео ты узнаешь главный секрет.",
    "В конце будет неожиданный поворот — не пропусти.",
    "Через 30 секунд я покажу одну деталь, которая всё меняет.",
    "Досмотри до финала — там самое важное.",
)
OPENERS_EN = (
    "By the end you'll see why — stick around.",
    "Watch this until the end — the twist is wild.",
    "I'll show you one detail in 30 seconds that changes everything.",
    "Stay till the end — the payoff is worth it.",
)


def _is_russian(text: str) -> bool:
    """Heuristic: ≥10% Cyrillic chars in the first 200 chars → RU."""
    sample = text[:200]
    cyr = sum(1 for ch in sample if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    return cyr >= max(5, len(sample) * 0.1)


def has_open_loop(script: str) -> bool:
    """Return True if the script's opening already plants a curiosity gap."""
    if not script or not script.strip():
        return False
    sentences = re.split(r"(?<=[.!?])\s+", script.strip())
    head = " ".join(sentences[:2]).strip()
    if not head:
        return False
    if "?" in head:
        return True
    if _LOOP_RE.search(head):
        return True
    return False


def pick_opener(script: str, *, rng: random.Random | None = None) -> str:
    pool = OPENERS_RU if _is_russian(script or "") else OPENERS_EN
    r = rng or random
    return r.choice(pool)


def ensure_open_loop(script: str, *, rng: random.Random | None = None) -> str:
    """If the script already has a loop opener, return it unchanged.
    Otherwise prepend a language-matched opener as a separate sentence.
    """
    if not script:
        return script
    if has_open_loop(script):
        return script
    opener = pick_opener(script, rng=rng)
    stripped = script.lstrip()
    logger.info(f"open_loop: prepended opener: '{opener[:50]}…'")
    return f"{opener} {stripped}"


def prompt_fragment() -> str:
    """LLM prompt instruction to bake the loop in at generation time."""
    return (
        "\n\n[OPEN LOOP — обязательно]\n"
        "Первое предложение скрипта ДОЛЖНО открывать петлю внимания: "
        "поставить вопрос или дать обещание, которое будет раскрыто "
        "только в самом финале ролика. Допустимые приёмы:\n"
        "  • прямой вопрос с '?' в конце,\n"
        "  • фраза-маркер: 'досмотри до конца', 'к концу видео ты узнаешь', "
        "'через 30 секунд покажу деталь, которая всё меняет'.\n"
        "Не раскрывай ответ в первых 5 секундах — это убивает retention."
    )
