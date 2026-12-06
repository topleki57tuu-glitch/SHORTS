"""
Quiz Card Inject (ZA companion).

The ``quiz_card`` overlay needs a script that *contains* a quiz block —
``extract_quiz`` in ``quiz_card.py`` looks for the regex

    (quiz|вопрос|выбери|угадай) ... ?
    A. <option a>
    B. <option b>

When the LLM doesn't naturally produce that pattern, the overlay is
silently skipped (we saw this on videos 117 and 119: 0/2 quiz cards
even though ``QUIZ_CARDS_ENABLED=True``). This module supplies a
prompt fragment that *instructs* the LLM to embed exactly the shape
``extract_quiz`` knows how to parse.

Probability-gated so we don't force a quiz onto every single video —
some scripts work better as straight narrative. Default 0.5 means
roughly half the videos get a quiz, half don't, giving a clean A/B
signal once analytics roll in.

Architecture mirrors ``mid_hook`` / ``story_arc`` exactly:
  - ``prompt_fragment`` returns the directive string (or "" when off /
    not picked this run).
  - ``has_quiz`` / ``validate`` / ``log_validation`` mirror the
    upstream regex so we can tell when the LLM ignored us.
"""
from __future__ import annotations

import random
import re

from config import settings
from core.logger import logger


# Mirror the parser regex from ``core.quiz_card._QUIZ_RE`` so validation
# stays in lock-step with extraction.
_HAS_QUIZ_RE = re.compile(
    r"(?:quiz|вопрос|выбери|угадай)[^?]*\?"
    r".*?A[.):]\s*.+?\s+B[.):]\s*.+?(?:[?.!\n]|$)",
    re.IGNORECASE | re.DOTALL,
)


# ─── Public helpers ──────────────────────────────────────────────────────────

def has_quiz(script: str) -> bool:
    """True when ``script`` already contains a parseable quiz block."""
    if not script:
        return False
    return bool(_HAS_QUIZ_RE.search(script))


def maybe_prompt_fragment(*, lang: str | None = None) -> str:
    """Decide *this run* whether to inject a quiz directive into the prompt.

    Returns the LLM directive string when picked; "" otherwise (so the
    caller can splice unconditionally without an outer if). Probability-
    gating uses :data:`settings.QUIZ_INJECT_PROBABILITY` (default 0.5).
    """
    if not getattr(settings, "QUIZ_CARDS_ENABLED", False):
        return ""
    if not getattr(settings, "QUIZ_INJECT_ENABLED", True):
        return ""

    p = float(getattr(settings, "QUIZ_INJECT_PROBABILITY", 0.5))
    # Accept the closed range [0, 1]: p=0 means "never inject" (useful
    # for A/B disabling), p=1 means "always". Out-of-range values fall
    # back to the safe default rather than silently injecting.
    if not (0.0 <= p <= 1.0):
        p = 0.5
    if p <= 0.0 or random.random() >= p:
        return ""

    lang = (lang or getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    if lang.startswith("ru"):
        return _FRAGMENT_RU
    return _FRAGMENT_EN


def validate(script: str) -> dict:
    """Used by ``log_validation``; returns {required, ok, found}."""
    found = has_quiz(script)
    return {"required": True, "ok": found, "found": found}


def log_validation(script: str) -> None:
    """Emit an INFO/WARN line so we can see whether the LLM obeyed."""
    if not has_quiz(script):
        logger.warning(
            "quiz_inject: LLM did not embed a parseable quiz block; "
            "the ZA quiz_card overlay will be skipped for this video"
        )
    else:
        logger.info("quiz_inject: quiz block detected in script")


# ─── Directive templates ────────────────────────────────────────────────────

# Both templates are written so the LLM produces text that
# ``core.quiz_card._QUIZ_RE`` can parse without further post-processing:
#
#   <trigger> <question> ?
#   A. <short option a>
#   B. <short option b>
#
# We give two-three concrete examples — empirically LLMs follow few-shot
# templates more reliably than abstract specs. Russian first because
# that's our default channel language.

_FRAGMENT_RU = (
    "\n\n[QUIZ — обязательно]\n"
    "Примерно в середине ролика вставь короткий quiz-блок: "
    "1 вопрос (4-9 слов) + 2 варианта (A и B, каждый ≤ 4 слов). "
    "Используй ОДНО из триггер-слов в начале вопроса: "
    "`Угадай:` / `Вопрос:` / `Выбери:` / `Quiz:` — иначе оверлей не "
    "сработает. Формат строго такой:\n"
    "  Угадай: что быстрее — алгоритм A или B?\n"
    "  A. QuickSort\n"
    "  B. BubbleSort\n"
    "ИЛИ:\n"
    "  Вопрос: какой год запуска ChatGPT?\n"
    "  A. 2021\n"
    "  B. 2022\n"
    "Quiz активирует curiosity-gap и удерживает зрителя до раскрытия "
    "ответа. Обязательно вставь его в естественном месте, чтобы он "
    "вытекал из основного сюжета — не в самом начале и не в конце."
)

_FRAGMENT_EN = (
    "\n\n[QUIZ — required]\n"
    "Around the middle of the video, embed a short quiz block: "
    "1 question (4-9 words) + 2 options (A and B, each ≤ 4 words). "
    "Start the question with ONE of the trigger words: "
    "`Quiz:` / `Guess:` / `Pick:` — otherwise the overlay can't fire. "
    "Strict format:\n"
    "  Quiz: which one is faster?\n"
    "  A. QuickSort\n"
    "  B. BubbleSort\n"
    "OR:\n"
    "  Guess: when did ChatGPT launch?\n"
    "  A. 2021\n"
    "  B. 2022\n"
    "The quiz activates the curiosity gap and holds the viewer until "
    "the reveal. Place it in a natural narrative spot — not at the "
    "very beginning or end."
)
