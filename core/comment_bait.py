"""
Comment-bait phrase bandit (GB).

Picks a "comment X if Y" prompt to inject into the script's last sentence
and pinned reply seed. Prompts that historically drive the highest reply
rate (replies / views) get up-weighted via Thompson-style epsilon-greedy.

Why it matters: comments are a top-3 signal in the Shorts ranking
function. A 1% → 3% reply rate is a 3x signal strength on the same
audience, and reply rate is one of the cheapest metrics to move with
copy alone — no production cost.

The bandit operates on a curated YAML pool (`data/comment_bait.yaml`)
that the operator can extend. Each prompt has:
  - `id`: stable identifier
  - `text_ru`, `text_en`: localised prompt
  - `tone`: "question" | "challenge" | "vote" — for diversity sampling
  - `min_dur_s`: minimum video duration before it's eligible (some
    prompts only make sense for ≥30s scripts)

Reward = (replies_24h / views_24h). Refreshed by scheduler every 6h
from `data/auto_comment_log.yaml` and analytics_persist.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import yaml

from config import settings
from core.logger import logger


POOL_PATH = Path("data/comment_bait.yaml")
LOG_PATH = Path("data/comment_bait_log.yaml")

DEFAULT_POOL = [
    {
        "id": "vote_two",
        "text_ru": "Пиши «1» или «2» — какой вариант ближе?",
        "text_en": "Drop a 1 or 2 — which one resonates?",
        "tone": "vote",
        "min_dur_s": 0,
    },
    {
        "id": "challenge_try",
        "text_ru": "Попробуй сам и напиши, что получилось 👇",
        "text_en": "Try it and tell me what you got 👇",
        "tone": "challenge",
        "min_dur_s": 0,
    },
    {
        "id": "question_use",
        "text_ru": "А ты используешь это в работе? Расскажи в комментариях.",
        "text_en": "Are you using this at work? Tell me below.",
        "tone": "question",
        "min_dur_s": 15,
    },
    {
        "id": "agree_disagree",
        "text_ru": "Согласен или нет? Аргументируй в комментах.",
        "text_en": "Agree or disagree? Drop your reasoning below.",
        "tone": "vote",
        "min_dur_s": 0,
    },
    {
        "id": "more_examples",
        "text_ru": "Какой ещё пример добавить? Самый огонь — в Part 2.",
        "text_en": "What example should I cover next? Best one ships as Part 2.",
        "tone": "challenge",
        "min_dur_s": 22,
    },
    {
        "id": "rate_1_to_10",
        "text_ru": "Поставь оценку от 1 до 10 в комментах 👇",
        "text_en": "Rate 1-10 in the comments 👇",
        "tone": "vote",
        "min_dur_s": 0,
    },
]


def _load_pool() -> list[dict]:
    if not POOL_PATH.exists():
        try:
            POOL_PATH.parent.mkdir(parents=True, exist_ok=True)
            POOL_PATH.write_text(
                yaml.safe_dump(DEFAULT_POOL, allow_unicode=True), encoding="utf-8"
            )
        except Exception:
            pass
        return list(DEFAULT_POOL)
    try:
        data = yaml.safe_load(POOL_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list) and data:
            return data
    except Exception as e:
        logger.warning(f"comment_bait: pool load failed ({e}); using defaults")
    return list(DEFAULT_POOL)


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"impressions": {}, "weights": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"impressions": {}, "weights": {}}
    except Exception:
        return {"impressions": {}, "weights": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def pick(*, duration_s: float = 30.0, lang: str = "ru",
         epsilon: float = 0.25) -> dict | None:
    """Pick a bait prompt (or None if no eligible)."""
    pool = [p for p in _load_pool() if p.get("min_dur_s", 0) <= duration_s]
    if not pool:
        return None
    log = _load_log()
    weights = log.get("weights") or {}
    if random.random() < epsilon or not weights:
        chosen = random.choice(pool)
    else:
        def _w(p): return float(weights.get(p["id"], 0.5))
        # Roulette-wheel.
        total = sum(_w(p) for p in pool) or 1.0
        r = random.random() * total
        acc = 0.0
        chosen = pool[-1]
        for p in pool:
            acc += _w(p)
            if r <= acc:
                chosen = p
                break
    text = chosen.get(f"text_{lang[:2]}") or chosen.get("text_en") or ""
    if not text:
        return None
    return {"id": chosen["id"], "tone": chosen.get("tone"), "text": text}


def record_impression(bait_id: str, video_id: str | None = None) -> None:
    log = _load_log()
    bucket = log.setdefault("impressions", {}).setdefault(bait_id, {
        "shown": 0, "replies": 0, "views": 0,
    })
    bucket["shown"] = int(bucket.get("shown", 0) or 0) + 1
    bucket["last_video_id"] = video_id
    bucket["last_at"] = datetime.now(timezone.utc).isoformat()
    _save_log(log)


def credit(bait_id: str, *, replies: int, views: int) -> None:
    """Credit observed replies/views to a bait prompt."""
    log = _load_log()
    bucket = log.setdefault("impressions", {}).setdefault(bait_id, {
        "shown": 0, "replies": 0, "views": 0,
    })
    bucket["replies"] = int(bucket.get("replies", 0) or 0) + int(replies)
    bucket["views"] = int(bucket.get("views", 0) or 0) + int(views)
    _save_log(log)


def refresh_weights() -> dict:
    """Recompute per-bait weights from observed reply-rate."""
    log = _load_log()
    weights: dict[str, float] = {}
    for bait_id, b in (log.get("impressions") or {}).items():
        views = max(1, int(b.get("views", 0) or 0))
        replies = int(b.get("replies", 0) or 0)
        # Smoothed reply rate, scaled to [0, 1] (typical reply rates 0-3%).
        rate = replies / views
        weights[bait_id] = round(min(1.0, rate * 30.0), 4)
    log["weights"] = weights
    _save_log(log)
    return weights


def prompt_fragment(bait: dict | None) -> str:
    """LLM system-prompt fragment to enforce the bait phrase as last line."""
    if not bait:
        return ""
    return (
        "\nВ САМОЙ ПОСЛЕДНЕЙ строке скрипта добавь дословно эту фразу-затравку "
        f"для комментариев (не перефразируй): «{bait['text']}». "
        "Она должна звучать как естественное продолжение после CTA, не "
        "конкурировать с ним.\n"
    )


__all__ = ["pick", "record_impression", "credit", "refresh_weights", "prompt_fragment"]
