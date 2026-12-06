"""
LLM-based critic for the *first 1-2 seconds* of a script — the hook.

YouTube Shorts retention is decided in the first 3 seconds: if the hook
doesn't land, 50%+ of viewers swipe immediately. This module scores the
hook on three axes and decides whether to ship it or demand a retry.

Flow:
  1. Pipeline generates N script candidates (existing A/B pick in ab_select).
  2. After the best candidate is chosen, we extract its first 1-2 sentences
     (`extract_hook`) and score them (`score_hook`).
  3. If avg < HOOK_JUDGE_THRESHOLD and retries remain, the pipeline asks the
     script generator for a *hook-only* rewrite (`rewrite_hook`) and splices
     it into the original script.

This is fail-open: on any error we return the original script so a judge
outage never blocks a render.
"""
from __future__ import annotations

import json
import re
from typing import Any

from core.llm_service import llm_service
from core.logger import logger


DEFAULT_THRESHOLD = 7.0   # hooks must be HIGH quality — this is the whole video
MAX_HOOK_CHARS = 220      # ~1-2 sentences is all we judge

_SCORE_SYSTEM = (
    "Ты — продюсер вирусных YouTube Shorts. Оцениваешь САМЫЕ ПЕРВЫЕ 1-2 секунды "
    "ролика (hook) — то, что решает, остановится зритель или свайпнёт. "
    "Отвечаешь только валидным JSON без markdown."
)

_REWRITE_SYSTEM = (
    "Ты — редактор YouTube Shorts. Переписываешь ТОЛЬКО первое предложение "
    "(hook), сохраняя остальной скрипт. Hook должен быть <= 12 слов, с паттерн-"
    "интерраптом, конкретикой (цифра/имя/противопоставление) и open loop. "
    "Возвращаешь ТОЛЬКО новое первое предложение без кавычек."
)


def extract_hook(script: str, max_chars: int = MAX_HOOK_CHARS) -> str:
    """First 1-2 sentences, capped at max_chars."""
    if not script:
        return ""
    # Grab up to two sentence-enders.
    sents = re.split(r"(?<=[.!?])\s+", script.strip(), maxsplit=2)
    hook = " ".join(sents[:2]).strip()
    if len(hook) > max_chars:
        hook = hook[:max_chars].rsplit(" ", 1)[0] + "..."
    return hook


def _score_prompt(hook: str) -> str:
    return (
        f"Hook: «{hook}»\n\n"
        "Оцени по трём осям целыми баллами 1-10:\n"
        "1. pattern_interrupt — останавливает ли фраза скролл "
        "(неожиданность, провокация, странный факт)?\n"
        "2. specificity — есть ли конкретика (число, имя, год, сравнение)? "
        "Общие фразы = низкий балл.\n"
        "3. open_loop — создаёт ли интригу, которую зритель ХОЧЕТ закрыть?\n\n"
        "Ответ ТОЛЬКО одной строкой JSON:\n"
        '{"pattern_interrupt": <1-10>, "specificity": <1-10>, '
        '"open_loop": <1-10>, "fix": "<конкретная правка или \'ok\'>"}'
    )


async def score_hook(script_or_hook: str) -> dict[str, Any]:
    """Return {avg, pattern_interrupt, specificity, open_loop, fix, ok}.

    Accepts either a full script (we extract the hook) or a pre-extracted hook.
    """
    hook = extract_hook(script_or_hook) if len(script_or_hook) > MAX_HOOK_CHARS else script_or_hook
    if not hook.strip():
        return {"ok": False, "avg": 0.0, "fix": "empty hook"}

    try:
        raw = await llm_service.generate(_score_prompt(hook), _SCORE_SYSTEM)
        from core.llm_json import loads_lenient
        data = loads_lenient(raw) or {}
        pi = float(data.get("pattern_interrupt") or 0)
        sp = float(data.get("specificity") or 0)
        ol = float(data.get("open_loop") or 0)
        avg = round((pi + sp + ol) / 3, 2)
        return {
            "ok": True,
            "avg": avg,
            "pattern_interrupt": pi,
            "specificity": sp,
            "open_loop": ol,
            "fix": str(data.get("fix") or "")[:200],
            "hook": hook,
        }
    except Exception as e:
        logger.warning(f"hook_judge score failed: {e}")
        return {"ok": True, "avg": 10.0, "fix": f"judge-failed: {e}"}


async def rewrite_hook(script: str, topic: str = "", fix_hint: str = "") -> str:
    """Ask the LLM to rewrite just the first sentence. Returns the new script
    (old first sentence replaced) or the original script on any failure.
    """
    if not script:
        return script
    sents = re.split(r"(?<=[.!?])\s+", script.strip(), maxsplit=1)
    old_hook = sents[0] if sents else script
    rest = sents[1] if len(sents) > 1 else ""

    prompt = (
        f"Тема ролика: {topic or '(не указана)'}\n"
        f"Старый hook: «{old_hook}»\n"
    )
    if fix_hint:
        prompt += f"Замечание редактора: {fix_hint}\n"
    prompt += "\nНапиши ОДИН новый hook (<= 12 слов):"

    try:
        new_hook = await llm_service.generate(prompt, _REWRITE_SYSTEM)
        new_hook = new_hook.strip().strip("«»\"'")
        # Cap hook length — prevents runaway LLM output.
        if not new_hook or len(new_hook) > 200:
            return script
        # Ensure it ends with terminal punctuation for clean splicing.
        if not re.search(r"[.!?]$", new_hook):
            new_hook += "."
        return f"{new_hook} {rest}".strip()
    except Exception as e:
        logger.warning(f"hook_judge rewrite failed: {e}")
        return script


async def polish_hook_if_weak(
    script: str,
    *,
    topic: str = "",
    threshold: float = DEFAULT_THRESHOLD,
    max_retries: int = 1,
) -> str:
    """Score hook; if below threshold, rewrite and re-score. Returns final script.

    `max_retries` is the number of rewrite attempts. Defaults to 1 because
    a single retry usually suffices and each call costs an LLM round-trip.
    """
    current = script
    for attempt in range(max_retries + 1):
        res = await score_hook(current)
        if not res.get("ok"):
            return current
        avg = res["avg"]
        if avg >= threshold:
            if attempt > 0:
                logger.info(f"hook_judge: polished on attempt #{attempt} -> avg={avg}")
            else:
                logger.debug(f"hook_judge: hook ok (avg={avg})")
            return current
        if attempt >= max_retries:
            logger.info(
                f"hook_judge: keeping weak hook (avg={avg}, threshold={threshold}) "
                f"after {attempt} rewrites — fix hint was: {res.get('fix','')!r}"
            )
            return current
        logger.info(
            f"hook_judge: REWRITE #{attempt+1} (avg={avg} < {threshold}); "
            f"hint: {res.get('fix','')[:100]!r}"
        )
        current = await rewrite_hook(current, topic=topic, fix_hint=res.get("fix", ""))
    return current
