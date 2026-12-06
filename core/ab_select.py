"""
A/B selection helpers.

Generate multiple candidates (scripts, titles) in parallel and pick the best
via an LLM judge. Falls back to the first candidate on any failure so the
pipeline never blocks on a judge call.
"""

import asyncio
import json
import re

from core.llm_service import llm_service
from core.logger import logger


JUDGE_SYSTEM_RU = (
    "Ты — продюсер вирусных YouTube Shorts на русском. "
    "Тебе дают N кандидатов. Ты выбираешь ОДИН лучший по критериям: "
    "(1) сила хука в первые 1.5 секунды, "
    "(2) конкретность (числа, имена, годы), "
    "(3) удержание до конца (паттерн-интерапт + open loop), "
    "(4) разговорный энергичный тон без штампов. "
    "Возвращай ТОЛЬКО JSON: {\"best\": <index 0..N-1>, \"reason\": \"кратко\"}."
)

JUDGE_SYSTEM_TITLE_RU = (
    "Ты — SEO-эксперт YouTube Shorts на русском. "
    "Из списка тайтлов выбери ОДИН с максимальным CTR: "
    "цепляющий, конкретный, до 70 знаков, без воды. "
    "Возвращай ТОЛЬКО JSON: {\"best\": <index>, \"reason\": \"кратко\"}."
)


async def _judge(system: str, prompt: str, n: int) -> int:
    # Inject real-world feedback (top-performing past titles + retention).
    try:
        from core.feedback import format_judge_feedback
        fb = format_judge_feedback(n=5)
        if fb:
            system = system + fb
    except Exception:
        pass
    try:
        raw = await llm_service.generate(prompt, system)
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
        idx = int(data.get("best", 0))
        if 0 <= idx < n:
            logger.info(f"A/B judge picked #{idx}: {data.get('reason','')[:120]}")
            return idx
    except Exception as e:
        logger.warning(f"A/B judge failed ({e}); defaulting to candidate 0")
    return 0


async def pick_best_script(generate_one_coro_factory, n: int = 2) -> str:
    """Run `generate_one_coro_factory()` n times in parallel and pick the best.

    `generate_one_coro_factory` is a zero-arg callable returning a fresh coroutine
    each time it's called (so we can await N independent generations).
    """
    if n < 2:
        return await generate_one_coro_factory()

    scripts: list[str] = []
    results = await asyncio.gather(
        *[generate_one_coro_factory() for _ in range(n)], return_exceptions=True
    )
    for r in results:
        if isinstance(r, Exception):
            logger.warning(f"A/B script gen failed: {r}")
            continue
        if r and r.strip():
            scripts.append(r.strip())

    if not scripts:
        # last-resort: try once more synchronously
        return await generate_one_coro_factory()
    if len(scripts) == 1:
        return scripts[0]

    listing = "\n\n".join(f"=== Кандидат {i} ===\n{s}" for i, s in enumerate(scripts))
    idx = await _judge(JUDGE_SYSTEM_RU, listing + "\n\nВыбери лучший:", len(scripts))
    return scripts[idx]


async def pick_best_title(titles: list[str]) -> int:
    """Return index of the best title."""
    titles = [t for t in titles if t and t.strip()]
    if not titles:
        return 0
    if len(titles) == 1:
        return 0
    listing = "\n".join(f"{i}: {t}" for i, t in enumerate(titles))
    return await _judge(JUDGE_SYSTEM_TITLE_RU, listing + "\n\nЛучший индекс:", len(titles))
