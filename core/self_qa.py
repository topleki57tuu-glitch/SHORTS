"""
Self-Q&A booster.

Generate 3 likely viewer questions + concise answers, plus a "seed" comment for
sparking discussion. Used to:
  1. Append a FAQ block to the YouTube description (helps SEO + dwell time).
  2. Optionally post one of the questions as a follow-up creator comment under
     the auto-pinned CTA, faking a conversation thread (boosts engagement).
"""

from __future__ import annotations
import json
import re

from core.llm_service import llm_service
from core.logger import logger


SYSTEM = (
    "Ты SEO-стратег YouTube. По теме и тексту шорта на русском сгенерируй "
    "3 ВОПРОСА, которые зритель задаст в комментариях, и КОРОТКИЕ ответы на них.\n"
    "Правила:\n"
    "  - Вопросы реалистичные, как пишут зрители (с маленькой буквы ок)\n"
    "  - Каждый вопрос ≤80 символов, ответ ≤140 символов\n"
    "  - Ответы конкретные, без воды, с примерами или цифрами где уместно\n"
    "  - Не повторяй фразы из самого скрипта дословно\n"
    "  - Также сгенерируй ОДНО provocative_seed — мнение/вопрос автора, "
    "    которое спровоцирует обсуждение в комментариях (1 предложение, до 140 символов).\n"
    "Возвращай ТОЛЬКО JSON: "
    "{\"qa\":[{\"q\":\"...\",\"a\":\"...\"},...x3], \"seed\":\"...\"}"
)


async def generate(topic: str, script: str) -> dict:
    """Return {'qa': [{q,a}], 'seed': '...'} or empty {} on failure."""
    prompt = (
        f"Тема: {topic}\n\nСкрипт:\n{(script or '')[:1500]}\n\n"
        "Сгенерируй JSON по правилам."
    )
    try:
        raw = await llm_service.generate(prompt, SYSTEM)
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
    except Exception as e:
        logger.warning(f"self_qa generation failed: {e}")
        return {}
    qa = data.get("qa") or []
    qa = [
        {"q": str(x.get("q", "")).strip()[:120], "a": str(x.get("a", "")).strip()[:200]}
        for x in qa if x.get("q") and x.get("a")
    ][:3]
    seed = str(data.get("seed", "")).strip()[:200]
    return {"qa": qa, "seed": seed}


def format_description_block(qa: list[dict]) -> str:
    """Plain-text FAQ block to append to a YouTube description."""
    if not qa:
        return ""
    lines = ["", "❓ Частые вопросы:"]
    for item in qa:
        lines.append(f"— {item['q']}")
        lines.append(f"  {item['a']}")
    return "\n".join(lines)
