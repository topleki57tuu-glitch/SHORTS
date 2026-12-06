"""
Fact-check pass for generated scripts.

Second LLM call reviews the script for:
  * Fabricated or implausible numbers / dates / names.
  * Internal contradictions.
  * Claims that sound confident but are likely invented.

If the reviewer finds issues, it returns a *rewritten* script that:
  * Softens invented specifics into plausible ranges.
  * Keeps the hook, structure and voice.
  * Preserves the 6-beat blank-line separation.

Any failure in the check keeps the original script (never blocks pipeline).
"""

import json
import re

from config import settings
from core.llm_service import llm_service
from core.logger import logger


SYSTEM_RU = (
    "Ты — строгий fact-checker для коротких видео-сценариев на русском. "
    "Тебе дают сценарий. Твоя задача: "
    "1) Найти явно выдуманные или неправдоподобные факты: "
    "   — точные проценты без источника («90% разработчиков»); "
    "   — benchmark-цифры («в 40 раз быстрее») без указания условий; "
    "   — версии/даты релизов (Python 3.13, GPT-4, React 19 и т.д.); "
    "   — цитаты в кавычках, приписанные реальным людям; "
    "   — названия библиотек/команд/методов, которых может не существовать; "
    "   — внутренние противоречия между битами сценария. "
    "2) Решить: нужно ли переписать (issues_found=true/false). "
    "3) Если да — переписать ТОЛЬКО проблемные фразы: "
    "   — точные выдуманные числа заменяй диапазонами («около 70–80%»); "
    "   — бенчмарки смягчай («значительно быстрее в некоторых сценариях»); "
    "   — сомнительные цитаты убирай или оставляй как обобщение; "
    "   — несуществующие API/методы заменяй на реально существующие или общие термины. "
    "СОХРАНИ структуру пустых строк между битами, хук и концовку, "
    "стиль остаётся энергичным и разговорным, длина ±10%. "
    "Вернуть строго JSON: "
    "{\"issues_found\": bool, \"issues\": [\"...\"], \"revised_script\": \"полный текст\"}. "
    "Если ничего править не надо — issues_found=false и revised_script=\"\"."
)

SYSTEM_EN = (
    "You are a strict fact-checker for short video scripts. "
    "Find obviously fabricated or implausible facts. Decide whether to rewrite. "
    "Preserve the blank-line structure between beats, keep the hook and voice. "
    "Return JSON: {\"issues_found\": bool, \"issues\": [\"...\"], \"revised_script\": \"full text\"}. "
    "Empty string for revised_script if nothing needs changing."
)


async def fact_check(script: str) -> tuple[str, dict]:
    """Return (possibly revised) script and a report dict.

    Report: {"changed": bool, "issues": [...], "error": str|None}
    """
    if not script or len(script.strip()) < 40:
        return script, {"changed": False, "issues": [], "error": "script too short"}

    sys = SYSTEM_RU if settings.CONTENT_LANGUAGE == "ru" else SYSTEM_EN
    prompt = f"Сценарий:\n{script.strip()}\n\nJSON:"

    try:
        raw = await llm_service.generate(prompt, sys)
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
        issues = [str(x) for x in data.get("issues", []) if str(x).strip()]
        revised = str(data.get("revised_script", "") or "").strip()
        if data.get("issues_found") and revised and len(revised) >= len(script) * 0.5:
            logger.info(f"fact_check: rewrote script ({len(issues)} issues): {issues[:3]}")
            return revised, {"changed": True, "issues": issues, "error": None}
        logger.info(f"fact_check: OK ({len(issues)} notes)")
        return script, {"changed": False, "issues": issues, "error": None}
    except Exception as e:
        logger.warning(f"fact_check failed ({e}); using original")
        return script, {"changed": False, "issues": [], "error": str(e)}
