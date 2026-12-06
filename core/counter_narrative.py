"""
Counter-narrative topic generator.

"All everyone says X, but actually Y" is the single strongest hook formula
for engagement: it polarises, drives comments, and the YT algorithm rewards
debate threads. This module owns a pool of mainstream takes in the AI/dev
niche and generates a defensible counter-position for each via the LLM.

Defensibility matters — pure clickbait counters ("AI is useless") burn
credibility. We use the research module to ground the counter-thesis in
real facts so the script LLM has substance to argue with.

Pool sources (data/counter_narrative_pool.yaml — auto-seeded):
  takes:
    - "Промпт-инжиниринг — это новая профессия"
    - "Локальные LLM скоро заменят API"
    - "AI заменит программистов в ближайшие 5 лет"

Each take is consumed at most once (tracked in seen file). When the pool
runs out, `consume()` returns None and lets other sources take over.
"""
from __future__ import annotations

import random
import time
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
POOL_PATH = _ROOT / "data" / "counter_narrative_pool.yaml"
SEEN_PATH = _ROOT / "data" / "counter_narrative_seen.yaml"


_DEFAULT_POOL = {
    "takes": [
        "Промпт-инжиниринг — это новая профессия",
        "Локальные LLM скоро заменят API",
        "AI заменит программистов в ближайшие 5 лет",
        "Чем больше параметров у модели — тем она умнее",
        "AI-агенты уже могут полностью автономно писать продакшн-код",
        "RAG решает проблему галлюцинаций",
        "Vibe-coding с курсором экономит 10x времени",
        "Чем длиннее контекст у модели — тем лучше ответы",
        "Все программисты должны срочно учить AI чтобы не остаться без работы",
        "Open-source модели догнали GPT-4",
        "Если правильно промптить — AI не ошибается",
        "Файнтюнинг своей модели всегда лучше промпт-инжиниринга",
        "AI заменит дизайнеров",
        "GitHub Copilot опаснее чем кажется потому что снижает квалификацию",
        "Reasoning-модели сделали обычные LLM устаревшими",
    ],
}


# --------------- pool / seen storage ---------------

def _ensure_pool() -> None:
    if POOL_PATH.exists():
        return
    POOL_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(POOL_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(_DEFAULT_POOL, f, allow_unicode=True, sort_keys=False)


def _load_pool() -> list[str]:
    _ensure_pool()
    try:
        with open(POOL_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        return [str(t).strip() for t in (d.get("takes") or []) if t and str(t).strip()]
    except Exception as e:
        logger.warning(f"counter_narrative: pool load failed ({e})")
        return list(_DEFAULT_POOL["takes"])


def _load_seen() -> set[str]:
    if not SEEN_PATH.exists():
        return set()
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        return {str(t) for t in (d.get("seen") or [])}
    except Exception:
        return set()


def _record_seen(take: str) -> None:
    seen = list(_load_seen())
    if take not in seen:
        seen.append(take)
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump({"seen": seen[-200:]}, f, allow_unicode=True, sort_keys=False)


# --------------- LLM counter-thesis ---------------

_COUNTER_SYSTEM_RU = (
    "Ты — критический аналитик IT/AI индустрии. Тебе дают MAINSTREAM-тезис "
    "(во что верит большинство). Ты возвращаешь DEFENSIBLE контр-тезис: "
    "конкретное возражение, которое реально можно обосновать фактами, "
    "а не просто провокационное «всё фигня».\n"
    "Возвращай ТОЛЬКО JSON: {\n"
    "  \"counter_thesis\": \"одно предложение, конкретное и спорное\",\n"
    "  \"key_arguments\": [\"арг1\", \"арг2\", \"арг3\"],   // 2-4 аргумента, каждый ≤120 знаков\n"
    "  \"hook_topic\": \"короткая тема для shorts (≤80 знаков), формат "
    "'Все говорят X, но Y' или похожий\"\n"
    "}"
)


async def generate_counter(mainstream_take: str) -> dict | None:
    """Ask the LLM for a defensible counter-position. Returns None on failure."""
    if not mainstream_take or not mainstream_take.strip():
        return None
    try:
        from core.llm_service import llm_service
        from core.llm_json import loads_lenient
    except Exception:
        return None
    prompt = (
        f"Mainstream-тезис: «{mainstream_take.strip()}»\n\n"
        f"Сформулируй обоснованный контр-тезис по правилам."
    )
    try:
        raw = await llm_service.generate(prompt, _COUNTER_SYSTEM_RU)
        data = loads_lenient(raw) or {}
    except Exception as e:
        logger.warning(f"counter_narrative: LLM failed ({e})")
        return None

    counter = str(data.get("counter_thesis") or "").strip()
    args = [str(a).strip() for a in (data.get("key_arguments") or [])
            if a and str(a).strip()]
    hook = str(data.get("hook_topic") or "").strip()
    if not counter or not hook or len(args) < 2:
        return None
    return {
        "mainstream": mainstream_take.strip(),
        "counter_thesis": counter[:240],
        "key_arguments": args[:4],
        "hook_topic": hook[:120],
    }


# --------------- public API ---------------

async def consume() -> dict | None:
    """Pick a fresh mainstream take, generate counter-thesis, return a topic
    config compatible with the scheduler's `_vetted` flow.

    Shape (drop-in for `pick_topic`):
      {
        "topic": <hook_topic>,
        "format_type": "educational",
        "hook_style": "shock",
        "content_type": "opinion",
        "cta_type": "comment",
        "_counter_mainstream": <original mainstream take>,
        "_counter_arguments": [..],
      }
    None when pool exhausted or LLM down.
    """
    if not getattr(settings, "COUNTER_NARRATIVE_ENABLED", True):
        return None
    pool = _load_pool()
    seen = _load_seen()
    fresh = [t for t in pool if t not in seen]
    if not fresh:
        logger.info("counter_narrative: pool exhausted")
        return None
    take = random.choice(fresh)
    out = await generate_counter(take)
    if not out:
        return None
    _record_seen(take)
    cfg = {
        "topic": out["hook_topic"],
        "format_type": "educational",
        "hook_style": "shock",
        "content_type": "opinion",
        "cta_type": "comment",
        "_counter_mainstream": out["mainstream"],
        "_counter_arguments": out["key_arguments"],
        "_counter_thesis": out["counter_thesis"],
        "_picked_at": int(time.time()),
    }
    logger.info(
        f"counter_narrative: picked '{take[:60]}' -> '{cfg['topic'][:60]}'"
    )
    return cfg


def stats() -> dict:
    pool = _load_pool()
    seen = _load_seen()
    return {
        "pool_size": len(pool),
        "consumed": len(seen),
        "remaining": max(0, len(pool) - len(seen)),
    }
