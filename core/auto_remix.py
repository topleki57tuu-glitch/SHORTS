"""
Auto-remix top performers.

Periodically picks the channel's recent top videos (by views * retention),
asks the LLM to generate a fresh angle on the same thesis, and enqueues
the remix as a candidate topic. The remix is published as a stand-alone
Short tagged `remix_of=<original_video_id>` so the dashboard can correlate
parent/child performance.

Storage:
  - data/remix_queue.yaml    -> pending remix topics (consumed by scheduler)
  - data/auto_remix_log.yaml -> {original_video_id: {ts, new_topic, …}}
                                used to avoid re-remixing the same parent.

Pipeline integration: the scheduler's _pick_topic checks this queue with
`AUTO_REMIX_PROBABILITY` per tick before falling through to other sources.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from core.db import db
from core.logger import logger
from core.models import Video


_ROOT = Path(__file__).resolve().parent.parent
QUEUE_PATH = _ROOT / "data" / "remix_queue.yaml"
LOG_PATH = _ROOT / "data" / "auto_remix_log.yaml"
_lock = threading.Lock()


_REMIX_SYSTEM_RU = (
    "Ты — продюсер YouTube Shorts. Тебе дают тему уже залетевшего ролика. "
    "Задача: придумать НОВУЮ тему-ремикс на тот же тезис, но под другим "
    "углом (контр-аргумент, более глубокий пример, частный кейс, "
    "сравнение). Тема — короткое предложение на русском. Без кавычек, "
    "без markdown."
)


# ----------- storage helpers -----------

def _load(path: Path, default: dict) -> dict:
    if not path.exists():
        return dict(default)
    try:
        with open(path, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        for k, v in default.items():
            d.setdefault(k, v)
        return d
    except Exception as e:
        logger.warning(f"auto_remix: load {path.name} failed ({e})")
        return dict(default)


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _load_queue() -> dict:
    return _load(QUEUE_PATH, {"items": []})


def _save_queue(d: dict) -> None:
    _save(QUEUE_PATH, d)


def _load_log() -> dict:
    return _load(LOG_PATH, {"remixed": {}})


def _save_log(d: dict) -> None:
    _save(LOG_PATH, d)


# ----------- public API -----------

def find_top_performers(
    *, window_days: int = 14, top_k: int = 3, min_views: int = 100,
) -> list[dict]:
    """Return top videos by score = views * (avg_view_pct/100).

    Excludes videos already remixed (logged in auto_remix_log.yaml) and
    videos that ARE themselves remixes (no recursive remix-of-remix).
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, window_days))
    log = _load_log()
    already_remixed: set[int] = {int(k) for k in (log.get("remixed") or {}).keys()
                                 if str(k).lstrip("-").isdigit()}

    with db.get_session() as s:
        rows = (
            s.query(
                Video.id, Video.topic, Video.script,
                Video.views, Video.avg_view_pct, Video.published_at,
            )
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at.isnot(None))
            .filter(Video.published_at >= cutoff)
            .all()
        )
    scored: list[dict] = []
    for vid, topic, script, views, ret, pub_at in rows:
        if vid in already_remixed:
            continue
        v = int(views or 0)
        r = float(ret or 0.0)
        if v < min_views:
            continue
        # Marker the auto-remix itself adds to topics — never re-remix.
        if topic and "[remix" in topic.lower():
            continue
        score = v * (r / 100.0 if r else 0.0)
        if score <= 0:
            continue
        scored.append({
            "video_id": vid,
            "topic": topic or "",
            "script": script or "",
            "views": v,
            "retention": r,
            "score": score,
        })
    scored.sort(key=lambda d: d["score"], reverse=True)
    return scored[:max(1, top_k)]


async def generate_remix_topic(original_topic: str, original_script: str = "") -> str:
    """Ask LLM for a fresh-angle topic. Returns "" on any error."""
    if not original_topic:
        return ""
    try:
        from core.llm_service import llm_service
    except Exception:
        return ""
    snippet = (original_script or "").strip().replace("\n", " ")[:400]
    prompt = (
        f"Залетевшая тема: «{original_topic}»\n"
        f"Краткий сценарий: {snippet or '(нет)'}\n\n"
        "Дай ОДНУ новую тему-ремикс (другой угол, тот же тезис, "
        "цепляющий заголовок до 80 знаков, без кавычек):"
    )
    try:
        raw = await llm_service.generate(prompt, _REMIX_SYSTEM_RU)
    except Exception as e:
        logger.debug(f"auto_remix: LLM failed ({e})")
        return ""
    line = (raw or "").strip().strip("«»\"' ").splitlines()[0] if raw else ""
    line = line.strip()[:120]
    return line


def enqueue(original_video_id: int, new_topic: str) -> None:
    if not new_topic:
        return
    with _lock:
        q = _load_queue()
        items = list(q.get("items") or [])
        # Skip exact-topic duplicates already pending.
        if any((it.get("topic") == new_topic) for it in items):
            return
        items.append({
            "topic": new_topic,
            "format_type": "educational",
            "_remix_of": int(original_video_id),
            "queued_at": int(time.time()),
        })
        q["items"] = items
        _save_queue(q)
        log = _load_log()
        log.setdefault("remixed", {})[str(int(original_video_id))] = {
            "ts": int(time.time()),
            "new_topic": new_topic,
        }
        _save_log(log)
    logger.info(
        f"auto_remix: queued remix of video {original_video_id} -> "
        f"'{new_topic[:60]}'"
    )


def consume() -> dict[str, Any] | None:
    """Pop one queued remix topic. Returns a topic-config dict or None."""
    with _lock:
        q = _load_queue()
        items = list(q.get("items") or [])
        if not items:
            return None
        item = items.pop(0)
        q["items"] = items
        _save_queue(q)
    return {
        "topic": item.get("topic", ""),
        "format_type": item.get("format_type", "educational"),
        "_remix_of": item.get("_remix_of"),
    }


def queue_size() -> int:
    return len(_load_queue().get("items") or [])


async def maybe_enqueue_remixes(*, max_per_run: int = 1, **kwargs) -> list[dict]:
    """Top-of-tick job: pick top performers, generate remixes, enqueue.

    Extra kwargs are forwarded to `find_top_performers`.
    Returns the list of newly-queued remix items.
    """
    top = find_top_performers(**kwargs)
    if not top:
        return []
    queued: list[dict] = []
    for parent in top:
        if len(queued) >= max(1, max_per_run):
            break
        new_topic = await generate_remix_topic(parent["topic"], parent["script"])
        if not new_topic:
            continue
        enqueue(parent["video_id"], new_topic)
        queued.append({"original": parent["video_id"], "new_topic": new_topic})
    if queued:
        logger.info(f"auto_remix: enqueued {len(queued)} remix(es): {queued}")
    return queued
