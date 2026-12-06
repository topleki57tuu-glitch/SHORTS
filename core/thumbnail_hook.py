"""
LLM-generated SHORT thumbnail hook (3-6 words) optimized for click-through.

Why: the current thumbnail uses the first sentence of the script which is often
too long. A YouTube Shorts thumbnail is glanced at for ~0.5s; the text needs to
be 3-6 words MAX, big, and pose a curiosity gap.

Cached per video_id so multiple thumbnail variant calls don't trigger LLM hits.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading

from config import settings
from core.llm_service import LLMService
from core.logger import logger


_CACHE: dict[int, str] = {}
_LOCK = threading.Lock()


SYSTEM = (
    "Ты пишешь подписи для превью YouTube Shorts на русском. "
    "Цель: максимальный CTR. Правила:\n"
    "- РОВНО 3-6 слов (СТРОГО).\n"
    "- Заглавные буквы, без точки в конце.\n"
    "- Создай curiosity gap, шок или контраст. Цифры приветствуются.\n"
    "- Никаких эмодзи, кавычек, ника. Только сами слова.\n"
    "- Никаких clickbait-обманов; обещание должно соответствовать теме.\n"
    "Примеры удачных подписей:\n"
    "  ТЫ ПИШЕШЬ КОД НЕПРАВИЛЬНО\n"
    "  GPT ПРОТИВ CLAUDE: КТО СИЛЬНЕЕ?\n"
    "  3 ОШИБКИ JUNIOR-РАЗРАБОТЧИКА\n"
    "  ПОЧЕМУ ASYNC НЕ ВСЕГДА БЫСТРЕЕ\n"
    "Возвращай ТОЛЬКО JSON: {\"hook\":\"ТВОЯ ПОДПИСЬ\"}."
)


def _clean(text: str) -> str:
    text = re.sub(r"[\"'`«»“”]+", "", text or "").strip()
    text = re.sub(r"[.!?…]+$", "", text).strip()
    # Strip emojis / non-letter symbols at edges.
    text = re.sub(r"^[^\wА-ЯЁ]+|[^\wА-ЯЁ?]+$", "", text).strip()
    return text.upper()


def _validate(hook: str) -> bool:
    words = hook.split()
    return 3 <= len(words) <= 6 and len(hook) <= 60


async def _generate_async(topic: str, script: str) -> str:
    prompt = (
        f"Тема видео: {topic}\n\n"
        f"Скрипт (первые 400 символов):\n{script[:400]}\n\n"
        "Сгенерируй CTR-ориентированную подпись для превью."
    )
    # Runs inside a throwaway loop (asyncio.run in generate_hook, on a
    # worker thread). Use a private client, closed within this same loop,
    # so the shared singleton is never touched here — keeps this hot path
    # (every video) from emitting an aclose-on-dead-loop warning later.
    # The shared singleton's own loop-rebind guard still covers any other
    # cross-loop caller as a safety net.
    llm = LLMService()
    try:
        raw = await llm.generate(prompt, SYSTEM)
    finally:
        await llm.close()
    try:
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
        hook = _clean(data.get("hook", ""))
    except Exception:
        # Fallback: take first line.
        hook = _clean(raw.splitlines()[0]) if raw else ""
    if not _validate(hook):
        logger.warning(f"thumbnail_hook: invalid LLM output '{hook}'; will fallback")
        return ""
    return hook


def generate_hook(topic: str, script: str, video_id: int) -> str:
    """Return a short punchy hook for the thumbnail. Cached per video_id.

    Returns an empty string on failure — caller should fall back to
    `_hook_from_script` from `core.thumbnail` in that case.
    """
    with _LOCK:
        cached = _CACHE.get(video_id)
        if cached is not None:
            return cached

    try:
        # Run the async LLM call from a sync context (thumbnail.extract is sync).
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = None
        if loop and loop.is_running():
            # Called from inside an event loop — use a fresh one in a thread.
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                hook = pool.submit(asyncio.run, _generate_async(topic, script)).result(timeout=45)
        else:
            hook = asyncio.run(_generate_async(topic, script))
    except Exception as e:
        logger.warning(f"thumbnail_hook: LLM call failed ({e}); using fallback")
        hook = ""

    with _LOCK:
        _CACHE[video_id] = hook
    if hook:
        logger.info(f"thumbnail_hook: '{hook}' (video {video_id})")
    return hook
