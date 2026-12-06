"""
Series pinned "Part 2" comment (CG).

When publishing episode N of a series whose episode N-1 already exists
on YouTube, post a top-level comment on episode N-1 pointing at
episode N. This creates a binge-loop pinned at the top of viewer
comments — every new episode revives traffic on the previous one.

Also posts on N's own video a "← previous part" pointer if N-1 exists.
Both comments use the `youtube_publisher.post_comment` API; pinning is
manual (YT doesn't expose pinning), but creator badge gives visual
distinction.

Idempotency: each (series_id, episode_n) → (target_external_id) is
recorded in `data/series_pin_log.yaml` to avoid double-posting on
re-runs.
"""
from __future__ import annotations

import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "series_pin_log.yaml"
_lock = threading.Lock()


_NEXT_TEMPLATES_RU = (
    "🔥 Часть {n} уже здесь → https://youtu.be/{vid}",
    "▶ Продолжение в следующей части: https://youtu.be/{vid}",
    "Следующий разбор → https://youtu.be/{vid}",
)
_PREV_TEMPLATES_RU = (
    "↩ Если пропустил начало → https://youtu.be/{vid}",
    "📌 Предыдущая часть: https://youtu.be/{vid}",
)


def _load() -> dict:
    if not LOG_PATH.exists():
        return {"posted": {}}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("posted", {})
        return d
    except Exception as e:
        logger.warning(f"series_pin: load failed ({e})")
        return {"posted": {}}


def _save(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def _is_posted(target_id: str, marker: str) -> bool:
    d = _load()
    return bool((d.get("posted") or {}).get(f"{target_id}:{marker}"))


def _mark_posted(target_id: str, marker: str, comment_id: str) -> None:
    with _lock:
        d = _load()
        d.setdefault("posted", {})[f"{target_id}:{marker}"] = comment_id
        _save(d)


def post_series_pointers(
    *, series_id: str, current_n: int, current_external_id: str,
) -> dict:
    """Post pointer comments on adjacent episode videos.

    Returns {'next_on_prev': cid or None, 'prev_on_current': cid or None}.
    Skips silently when:
      - series_id is empty,
      - the prev episode has no external_id yet,
      - we've already posted to that target (idempotency).
    """
    out = {"next_on_prev": None, "prev_on_current": None}
    if not series_id or not current_external_id or current_n < 1:
        return out
    try:
        from core.series import snapshot
        from core.youtube_publisher import youtube_publisher
    except Exception as e:
        logger.debug(f"series_pin: imports failed ({e})")
        return out

    try:
        snap = snapshot() or {}
        s = (snap.get("series") or {}).get(series_id) or {}
        episodes = s.get("episodes") or []
    except Exception as e:
        logger.debug(f"series_pin: snapshot failed ({e})")
        return out

    # Find episode N-1 by `n`.
    prev_ep = next((e for e in episodes if int(e.get("n") or 0) == current_n - 1), None)
    prev_external = None
    if prev_ep:
        try:
            from core.db import db
            from core.models import Video
            with db.get_session() as sess:
                v = sess.query(Video).filter(Video.id == prev_ep.get("video_id")).first()
                if v and v.external_id:
                    prev_external = v.external_id
        except Exception as e:
            logger.debug(f"series_pin: prev lookup failed ({e})")

    # Post "next" pointer on prev episode.
    if prev_external and not _is_posted(prev_external, f"next_to_{current_n}"):
        import random
        tpl = random.choice(_NEXT_TEMPLATES_RU)
        text = tpl.format(n=current_n, vid=current_external_id)
        try:
            cid = youtube_publisher.post_comment(prev_external, text)
            if cid:
                _mark_posted(prev_external, f"next_to_{current_n}", cid)
                out["next_on_prev"] = cid
                logger.info(
                    f"series_pin: posted 'part {current_n}' pointer on {prev_external}"
                )
        except Exception as e:
            logger.warning(f"series_pin: next-pointer failed ({e})")

    # Post "previous" pointer on current episode.
    if prev_external and not _is_posted(current_external_id, "prev_pointer"):
        import random
        tpl = random.choice(_PREV_TEMPLATES_RU)
        text = tpl.format(vid=prev_external)
        try:
            cid = youtube_publisher.post_comment(current_external_id, text)
            if cid:
                _mark_posted(current_external_id, "prev_pointer", cid)
                out["prev_on_current"] = cid
                logger.info(
                    f"series_pin: posted 'prev part' pointer on {current_external_id}"
                )
        except Exception as e:
            logger.warning(f"series_pin: prev-pointer failed ({e})")

    return out
