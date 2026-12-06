"""
Controversy auditor (CE).

The strongest comment-driver in Shorts is a single debatable statement.
Without it, viewers nod along and scroll past; with it, they argue in
the replies — and comment-rate is one of the top algorithmic ranking
signals.

This module does two things:

  1. **Heuristic check** — fast regex/keyword pass that flags scripts
     containing classic contrarian markers ("все", "никто", "всегда",
     "никогда", "everyone", "nobody", "always", "never"). No LLM cost.
  2. **LLM judge** (optional) — when the heuristic fails, ask the LLM
     whether the script has at least ONE clearly debatable claim. Used
     for the regenerate-or-keep decision; cost = 1 LLM call.

Returned report has `score` ∈ [0..3]:
  * 0 → no controversy at all (likely flat/safe)
  * 1 → mild (one soft contrarian phrase)
  * 2 → present (one strong absolute claim)
  * 3 → strong (multiple debatable statements)
"""
from __future__ import annotations

import re

from core.logger import logger


ABSOLUTE_MARKERS_RU = (
    r"\bвсе\b", r"\bвсех\b", r"\bвсегда\b", r"\bникто\b", r"\bникогда\b",
    r"\bни\s+один\b", r"\bкаждый\b", r"\bлюбой\b",
)
ABSOLUTE_MARKERS_EN = (
    r"\beveryone\b", r"\beverybody\b", r"\beverything\b",
    r"\bnobody\b", r"\bno\s+one\b", r"\balways\b", r"\bnever\b",
    r"\bany\s+\w+\b",
)
CONTRARIAN_PHRASES = (
    r"теря(ют|ете)\s+время",
    r"бесполезн",
    r"переоценен",
    r"перехвален",
    r"враньё",
    r"миф\s+о",
    r"ошиб(ка|аются|аетесь)",
    r"on\s+the\s+wrong\s+track",
    r"is\s+a\s+myth",
    r"is\s+overrated",
    r"is\s+useless",
)
_ABSOLUTE_RE = re.compile(
    "|".join(ABSOLUTE_MARKERS_RU + ABSOLUTE_MARKERS_EN),
    re.IGNORECASE | re.UNICODE,
)
_CONTRARIAN_RE = re.compile(
    "|".join(CONTRARIAN_PHRASES),
    re.IGNORECASE | re.UNICODE,
)


def heuristic_score(script: str) -> dict:
    """Return {'score': int, 'absolutes': int, 'contrarian_hits': int}."""
    if not script:
        return {"score": 0, "absolutes": 0, "contrarian_hits": 0, "ok": False}
    abs_hits = len(_ABSOLUTE_RE.findall(script))
    con_hits = len(_CONTRARIAN_RE.findall(script))
    score = 0
    if abs_hits >= 1:
        score += 1
    if abs_hits >= 3:
        score += 1
    if con_hits >= 1:
        score += 1
    score = min(3, score)
    return {
        "score": score,
        "absolutes": abs_hits,
        "contrarian_hits": con_hits,
        "ok": score >= 1,
    }


_LLM_SYSTEM = (
    "Ты редактор виральных YouTube Shorts. Тебе дают сценарий ролика.\n"
    "Ответь ОДНИМ числом (0/1/2/3), оценивая, есть ли в нём хотя бы одно "
    "СПОРНОЕ утверждение, которое заставит часть зрителей возразить в "
    "комментариях:\n"
    "  0 — нет, всё нейтрально / общепринято\n"
    "  1 — есть мягкое контр-мнение\n"
    "  2 — есть одно резкое/абсолютное утверждение\n"
    "  3 — несколько спорных тезисов\n"
    "Возвращай ТОЛЬКО цифру."
)


async def llm_score(script: str) -> int:
    """LLM-grade controversy 0..3. Returns -1 on failure."""
    if not script:
        return -1
    try:
        from core.llm_service import llm_service
        raw = await llm_service.generate(
            f"Сценарий:\n{script.strip()[:2000]}\n\nОценка:",
            _LLM_SYSTEM,
        )
    except Exception as e:
        logger.warning(f"controversy: LLM failed ({e})")
        return -1
    m = re.search(r"\b([0-3])\b", str(raw or ""))
    if not m:
        return -1
    return int(m.group(1))


async def audit(
    script: str, *,
    use_llm: bool = True,
    min_score: int = 1,
) -> dict:
    """Full audit. Returns {'ok', 'score', 'method', 'heuristic'}.

    If heuristic already meets `min_score`, we skip the LLM. Otherwise
    LLM gets the deciding vote.
    """
    heur = heuristic_score(script)
    if heur["score"] >= min_score or not use_llm:
        return {
            "ok": heur["score"] >= min_score,
            "score": heur["score"],
            "method": "heuristic",
            "heuristic": heur,
        }
    lscore = await llm_score(script)
    if lscore < 0:
        # LLM failed → trust the heuristic outcome.
        return {
            "ok": heur["score"] >= min_score,
            "score": heur["score"],
            "method": "heuristic_fallback",
            "heuristic": heur,
        }
    return {
        "ok": lscore >= min_score,
        "score": lscore,
        "method": "llm",
        "heuristic": heur,
    }


def prompt_fragment() -> str:
    return (
        "\n\n[CONTROVERSY]\n"
        "В сценарии должно быть хотя бы ОДНО СПОРНОЕ утверждение — "
        "категоричное мнение, абсолютная формулировка ('все', 'никто', "
        "'всегда') или контр-интуитивный тезис, который часть зрителей "
        "захочет оспорить в комментариях. Без этого ролик теряет engagement."
    )
