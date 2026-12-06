"""
Story-arc script mode.

Most YouTube Shorts are bullet-point fact-lists ("3 факта о X"). Narrative
arcs (setup → tension → reveal → payoff) hold attention substantially
longer because the human brain tracks unresolved goals through the whole
clip — viewers physically *can't* stop watching mid-arc the way they can
abandon a fact-list at fact #2.

We probabilistically swap the default prompt for a story-arc one. The
probability is tunable via `settings.STORY_ARC_PROBABILITY` (0.0..1.0).
"""
from __future__ import annotations

import random

from config import settings


_FRAGMENT_RU = (
    "\n\n# STORY-ARC MODE (вместо списка фактов — НАРРАТИВ)\n"
    "Сценарий должен идти как короткая ИСТОРИЯ из 4 актов в одном дыхании:\n"
    "  1. ЗАВЯЗКА (1-2 фразы): обыденная сцена / бытовой пример / привычное "
    "представление о теме.\n"
    "  2. НАПРЯЖЕНИЕ (2-3 фразы): что-то идёт не так / возникает противоречие "
    "/ открытый вопрос, на который зритель сам внутренне ищет ответ.\n"
    "  3. РАЗВЯЗКА-ПОВОРОТ (1-2 фразы): неожиданный реальный факт, "
    "переворачивающий завязку. Это самое плотное место — конкретные числа, "
    "имена, годы.\n"
    "  4. ПОСЛЕВКУСИЕ + CTA (1 фраза): короткая мысль-якорь и вопрос/призыв.\n"
    "ЖЁСТКО: НЕ начинай с фразы вроде «3 факта», «вот список», «расскажу про». "
    "Начни КОНКРЕТНОЙ сценкой / ситуацией / репликой. "
    "Зритель должен почувствовать что попал в начало истории, а не в лекцию."
)


def maybe_prompt_fragment() -> str:
    """Return the story-arc system-prompt addendum with probability
    `STORY_ARC_PROBABILITY`, otherwise "".

    Returning "" lets the caller fall through to the default fact-list
    style — keeps a healthy variety in the feed instead of flipping
    everything to narrative at once.
    """
    p = float(getattr(settings, "STORY_ARC_PROBABILITY", 0.0) or 0.0)
    if p <= 0:
        return ""
    if random.random() >= p:
        return ""
    return _FRAGMENT_RU
