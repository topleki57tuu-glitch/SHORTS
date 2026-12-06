"""
LLM-based topic-quality judge.

Before we burn TTS quota and ~5min of render time on a topic, we ask an LLM
to score it 1-10 across three axes:

    - curiosity_gap: does the title open a question the viewer wants closed?
    - specificity:   is it a concrete claim (number, name, comparison)?
    - shorts_fit:    can it be told meaningfully in <60s?

Anything below DEFAULT_THRESHOLD is rejected — the scheduler picks another
source on the next cycle. Cheap (one LLM call per topic) and high-leverage
because viral retention is mostly decided in the topic + first 3 seconds.
"""
from __future__ import annotations

import json
import re
from typing import Any

from core.llm_service import llm_service
from core.logger import logger


DEFAULT_THRESHOLD = 6.0  # average of 3 axes (1-10)

_SYSTEM = (
    "Ты — редактор YouTube Shorts на русском, специализирующийся на образовательных "
    "и tech-роликах. Оцениваешь, стоит ли снимать шорт по конкретной теме. "
    "Отвечаешь ТОЛЬКО валидным JSON без markdown."
)


def _build_prompt(topic: str, language: str = "ru") -> str:
    return (
        f"Тема: «{topic}»\n\n"
        "Оцени тему по трём осям, целыми баллами 1-10:\n"
        "1. curiosity_gap — насколько сильно тема создаёт информационный пробел "
        "(зритель ХОЧЕТ узнать ответ).\n"
        "2. specificity — есть ли конкретика (цифра, имя, сравнение, противопоставление). "
        "Расплывчатые темы = низкий балл.\n"
        "3. shorts_fit — можно ли осмысленно раскрыть за 30-60 секунд "
        "(если тема требует часа объяснений — низкий балл).\n\n"
        "Ответ ТОЛЬКО JSON одной строкой:\n"
        '{"curiosity_gap": <1-10>, "specificity": <1-10>, "shorts_fit": <1-10>, '
        '"verdict": "<одно предложение что улучшить или почему ок>"}'
    )


async def score_topic(topic: str, *, language: str = "ru") -> dict[str, Any]:
    """Return {avg, curiosity_gap, specificity, shorts_fit, verdict, ok}.

    On any failure returns ok=True with avg=10 — i.e. fail-OPEN so a temporary
    LLM outage never blocks the pipeline.
    """
    if not topic or not topic.strip():
        return {"ok": False, "avg": 0.0, "verdict": "empty topic"}

    try:
        raw = await llm_service.generate(_build_prompt(topic, language), _SYSTEM)
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
        cg = float(data.get("curiosity_gap") or 0)
        sp = float(data.get("specificity") or 0)
        sf = float(data.get("shorts_fit") or 0)
        avg = round((cg + sp + sf) / 3, 2)
        return {
            "ok": True,
            "avg": avg,
            "curiosity_gap": cg,
            "specificity": sp,
            "shorts_fit": sf,
            "verdict": str(data.get("verdict") or "")[:200],
        }
    except Exception as e:
        logger.warning(f"topic_judge failed for '{topic[:60]}': {e}")
        return {"ok": True, "avg": 10.0, "verdict": f"judge-failed (fail-open): {e}"}


async def passes_quality_bar(
    topic: str,
    *,
    threshold: float = DEFAULT_THRESHOLD,
    language: str = "ru",
) -> bool:
    """Convenience wrapper. Logs the score and returns True iff topic passes."""
    res = await score_topic(topic, language=language)
    if not res.get("ok"):
        return False
    avg = res["avg"]
    if avg < threshold:
        logger.info(
            f"topic_judge: REJECT '{topic[:60]}' "
            f"(avg={avg}, cg={res.get('curiosity_gap')}, "
            f"sp={res.get('specificity')}, sf={res.get('shorts_fit')}) "
            f"verdict={res.get('verdict')!r}"
        )
        return False
    logger.info(f"topic_judge: ACCEPT '{topic[:60]}' (avg={avg})")
    return True
