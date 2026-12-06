"""
Content quality auditor for generated scripts.

Different from the existing `hook_judge` (which only grades + rewrites the
opening sentence) — this is a *whole-script* gate. Before the technical
quality_gate (which checks LUFS / file size / etc.) ever sees the rendered
mp4, we LLM-score the script across four content axes:

  * hook          — does the first sentence stop the scroll?
  * specificity   — concrete numbers / names / dates / examples?
  * cta           — clear engagement nudge near the end?
  * coherence     — does the narrative flow without filler / repeats?

Score is 1-5 per axis. If the mean is below `SCRIPT_JUDGE_THRESHOLD`
(default 3.5), we regenerate up to `SCRIPT_JUDGE_MAX_RETRIES` times and
keep the best score. This catches AI slop *before* burning render compute
and raises the floor of what ships.
"""
from __future__ import annotations

from typing import Awaitable, Callable

from config import settings
from core.logger import logger


SCRIPT_JUDGE_AXES = ("hook", "specificity", "cta", "coherence")


_JUDGE_SYSTEM_RU = (
    "Ты — продюсер вирусных YouTube Shorts. Тебе дают тему и сценарий "
    "(на русском, 30-60 секунд при озвучке). Оцени сценарий по 4 осям "
    "по шкале 1-5 (целыми числами):\n"
    "  • hook — первая фраза останавливает скролл? "
    "(1=скучно/общими словами, 5=бьёт сразу).\n"
    "  • specificity — есть конкретика (числа, имена, годы, названия)? "
    "(1=вода, 5=плотно фактами).\n"
    "  • cta — финальный призыв к действию ясный? "
    "(1=отсутствует/слабый, 5=сильный и естественный).\n"
    "  • coherence — нарратив идёт без воды, повторов, обрывов? "
    "(1=рваный, 5=плотный поток).\n"
    "Также верни 'weakest' (имя самой слабой оси) и одну строку 'reason'.\n"
    "Возвращай ТОЛЬКО JSON: "
    '{"hook":N,"specificity":N,"cta":N,"coherence":N,'
    '"weakest":"...","reason":"..."}'
)


async def score_script(script: str, topic: str = "") -> dict:
    """LLM-score a script. Returns dict with axes + 'overall' (mean) +
    'weakest'/'reason'. Empty dict on failure."""
    if not script or not script.strip():
        return {}
    try:
        from core.llm_service import llm_service
        from core.llm_json import loads_lenient
    except Exception:
        return {}
    prompt = (
        f"Тема: {topic}\n\nСценарий:\n{script.strip()[:2000]}\n\nОцени."
    )
    try:
        raw = await llm_service.generate(prompt, _JUDGE_SYSTEM_RU)
        data = loads_lenient(raw) or {}
    except Exception as e:
        logger.warning(f"script_judge: LLM failed ({e})")
        return {}

    out: dict = {}
    for axis in SCRIPT_JUDGE_AXES:
        try:
            v = int(data.get(axis, 0) or 0)
        except Exception:
            v = 0
        out[axis] = max(1, min(5, v)) if v else 0
    if not all(out[axis] for axis in SCRIPT_JUDGE_AXES):
        # Missing axis means we can't trust the verdict — bail out.
        return {}
    out["overall"] = round(sum(out[a] for a in SCRIPT_JUDGE_AXES) / 4.0, 2)
    out["weakest"] = str(data.get("weakest") or "").strip()[:40]
    out["reason"] = str(data.get("reason") or "").strip()[:200]
    return out


async def judge_or_regenerate(
    gen_callable: Callable[[], Awaitable[str]],
    topic: str = "",
    *,
    threshold: float | None = None,
    max_retries: int | None = None,
) -> str:
    """Generate a script via `gen_callable`, score it, and regenerate if the
    overall score is below threshold. Returns the BEST script seen so far —
    even if every attempt was below threshold, the highest-scored one wins.

    `gen_callable` must be a zero-arg async factory returning a fresh script
    each time it's awaited (so we can request multiple independent generations).
    """
    if not getattr(settings, "SCRIPT_JUDGE_ENABLED", True):
        return await gen_callable()

    if threshold is None:
        threshold = float(getattr(settings, "SCRIPT_JUDGE_THRESHOLD", 3.5))
    if max_retries is None:
        max_retries = int(getattr(settings, "SCRIPT_JUDGE_MAX_RETRIES", 2))
    max_retries = max(0, max_retries)

    best_script = ""
    best_score: float = -1.0
    best_report: dict = {}

    for attempt in range(1 + max_retries):
        try:
            script = await gen_callable()
        except Exception as e:
            logger.warning(f"script_judge: generate failed on attempt {attempt+1} ({e})")
            continue
        if not script or not script.strip():
            continue
        report = await score_script(script, topic)
        score = float(report.get("overall", 0.0)) if report else 0.0
        logger.info(
            f"script_judge: attempt {attempt+1}/{1+max_retries} score={score:.2f} "
            f"weakest='{report.get('weakest', '?')}' reason='{report.get('reason', '')[:80]}'"
        )
        if score > best_score:
            best_score, best_script, best_report = score, script, report
        if score >= threshold:
            return script
    if best_script:
        logger.info(
            f"script_judge: kept best after {1+max_retries} attempts "
            f"(score={best_score:.2f}, threshold={threshold})"
        )
        return best_script
    # Pathological case: every attempt failed. Fall back to one final raw try.
    return await gen_callable()
