"""
Auto-playlists for series.

When a series-tagged video is published, ensure a YouTube playlist exists for
that series and append the video to it.

Mapping `series_id -> playlist_id` is cached in `data/playlists.yaml` so we
don't re-search every time.
"""

from __future__ import annotations
import threading
from pathlib import Path

import yaml

from core.logger import logger


MAPPING_PATH = Path(__file__).resolve().parent.parent / "data" / "playlists.yaml"
_lock = threading.Lock()


def _load() -> dict:
    if not MAPPING_PATH.exists():
        return {"series": {}}
    try:
        with open(MAPPING_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {"series": {}}
    except Exception as e:
        logger.warning(f"playlists load failed: {e}")
        return {"series": {}}


def _save(data: dict) -> None:
    MAPPING_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(MAPPING_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _series_meta(series_id: str) -> dict | None:
    try:
        from core.series import snapshot
        snap = snapshot()
        return (snap.get("series") or {}).get(series_id)
    except Exception as e:
        logger.warning(f"series snapshot failed: {e}")
        return None


def add_video(series_id: str, video_external_id: str) -> bool:
    """Idempotent: ensure playlist exists for `series_id`, append the video."""
    if not series_id or not video_external_id:
        return False

    from core.youtube_publisher import youtube_publisher

    meta = _series_meta(series_id) or {}
    title = meta.get("theme") or series_id
    description = (
        f"Серия «{title}». Эпизоды публикуются по одному в день. "
        f"Подписывайся, чтобы не пропустить."
    )

    with _lock:
        data = _load()
        pid = (data.get("series") or {}).get(series_id, {}).get("playlist_id")

    if not pid:
        pid = youtube_publisher.get_or_create_playlist(title, description, privacy="public")
        if not pid:
            return False
        with _lock:
            data = _load()
            data.setdefault("series", {})[series_id] = {
                "playlist_id": pid,
                "title": title,
            }
            _save(data)

    return youtube_publisher.add_to_playlist(pid, video_external_id)
