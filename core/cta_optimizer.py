"""
Dynamic CTA (call-to-action) optimizer.

A bandit picks one CTA phrase per video from a curated bank, weights its
choice by per-CTA sub-rate (subscribers-gained / views) measured on past
videos, and feeds the chosen phrase into the script generator as a hard
"end the script with this exact CTA" constraint.

Storage (`data/cta_perf.yaml`):
  videos:
    "<video_id>": "<cta_id>"
  weights:                       # cached, refreshed by refresh_weights()
    "<cta_id>": 0.62              # 0..1 normalized
  detail:
    "<cta_id>":
      sub_rate_pct: 1.4
      n_samples: 5

Selection: epsilon-greedy. With probability EPSILON we explore (uniform
across all CTAs), otherwise we sample weighted by `0.2 + weight` so
unseen CTAs still get a 0.6 baseline (encouraging exploration).
"""
from __future__ import annotations

import random
import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERF_PATH = _ROOT / "data" / "cta_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2
SUB_RATE_TARGET = 0.05  # 5% sub-rate ≈ excellent → score = 1.0
DEFAULT_EPSILON = 0.15


# Curated bank. Each CTA targets a single goal because mixed asks underperform.
CTAS: list[dict] = [
    # subscribe
    {"id": "sub_miss", "goal": "subscribe",
     "text": "Подпишись, чтобы не пропустить следующий разбор."},
    {"id": "sub_daily", "goal": "subscribe",
     "text": "Подпишись — выпускаю такое каждый день."},
    {"id": "sub_smart", "goal": "subscribe",
     "text": "Подпишись, если хочешь думать как инженер."},
    {"id": "sub_part2", "goal": "subscribe",
     "text": "Часть 2 уже в работе — подпишись, чтобы увидеть первым."},
    # comment
    {"id": "comm_opinion", "goal": "comment",
     "text": "А ты как думаешь? Напиши в комментариях."},
    {"id": "comm_disagree", "goal": "comment",
     "text": "Если не согласен — аргументируй в комментариях."},
    {"id": "comm_share_case", "goal": "comment",
     "text": "Расскажи свой случай в комментариях."},
    # save
    {"id": "save_later", "goal": "save",
     "text": "Сохрани, чтобы не искать потом."},
    {"id": "save_share", "goal": "save",
     "text": "Сохрани и отправь тому, кому надо это услышать."},
    # share
    {"id": "share_friend", "goal": "share",
     "text": "Скинь это другу-разработчику."},
    {"id": "share_team", "goal": "share",
     "text": "Покажи это своей команде."},
]


def _by_id() -> dict[str, dict]:
    return {c["id"]: c for c in CTAS}


# ----------- storage -----------

def _load() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("videos", {})
        d.setdefault("weights", {})
        return d
    except Exception as e:
        logger.warning(f"cta_optimizer: load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# ----------- public API -----------

def cta_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def pick_cta(*, epsilon: float = DEFAULT_EPSILON) -> dict:
    """Return one CTA dict from the bank. Epsilon-greedy bandit."""
    if not CTAS:
        return {"id": "noop", "goal": "subscribe", "text": ""}
    if random.random() < max(0.0, min(1.0, epsilon)):
        return random.choice(CTAS)
    weights_map = cta_weights()
    weights: list[float] = []
    for c in CTAS:
        w = weights_map.get(c["id"])
        weights.append(0.6 if w is None else 0.2 + float(w))  # baseline 0.6 unseen
    try:
        return random.choices(CTAS, weights=weights, k=1)[0]
    except Exception:
        return random.choice(CTAS)


def record_choice(video_id: int, cta_id: str) -> None:
    if not cta_id:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = cta_id
        _save(d)


def refresh_weights() -> dict[str, float]:
    """Recompute per-CTA sub-rate from published videos."""
    d = _load()
    by_video = d.get("videos") or {}
    if not by_video:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = s.query(Video.id, Video.views, Video.subs_gained).all()
    except Exception as e:
        logger.warning(f"cta_optimizer: db query failed ({e})")
        return cta_weights()
    stats: dict[int, tuple[int, int]] = {
        int(vid): (int(v or 0), int(sg or 0)) for vid, v, sg in rows
    }
    buckets: dict[str, list[float]] = {}
    for vid_str, cta_id in by_video.items():
        try:
            vid = int(vid_str)
        except (TypeError, ValueError):
            continue
        views, subs = stats.get(vid, (0, 0))
        if views < 50:
            continue
        rate = subs / views if views > 0 else 0.0
        buckets.setdefault(cta_id, []).append(rate)
    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for cid, vals in buckets.items():
        if len(vals) < MIN_SAMPLES:
            continue
        avg = sum(vals) / len(vals)
        weights[cid] = round(min(1.0, avg / SUB_RATE_TARGET), 3)
        detail[cid] = {"sub_rate_pct": round(avg * 100.0, 3),
                       "n_samples": len(vals)}
    with _lock:
        d = _load()
        d["weights"] = weights
        d["detail"] = detail
        _save(d)
    logger.info(f"cta_optimizer: weights refreshed: {weights}")
    return weights


def prompt_injection(cta: dict) -> str:
    """System-prompt fragment forcing the LLM to end the script with `cta.text`."""
    if not cta or not cta.get("text"):
        return ""
    return (
        f"\n\nЗакончи скрипт ОДНОЙ финальной фразой строго так: «{cta['text']}». "
        "Не перефразируй, не добавляй ничего после неё."
    )
