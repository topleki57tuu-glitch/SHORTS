"""
Per-video render report — observability without log-grep.

Why this exists
---------------
The pipeline composes a video out of ~15 independent subsystems (TTS, ducking,
SFX placement, beat-sync, scene-align, karaoke, emoji bursts, etc.). When a
single subsystem fails silently — like the ducking bug that produced a 2.12s
WAV for video #96 — the only way to diagnose it today is to grep the 4MB
``ai_shorts_factory.log`` file for the right video_id and hope nothing got
rotated. That doesn't scale.

This module provides a tiny structured-logging facade: each render writes one
JSON blob to ``videos.render_report``. The schema is intentionally additive —
new fields can be appended without migrations, missing fields just read as
None. Readers (CLI, dashboard) check what's there and skip what isn't.

Typical lifecycle
-----------------
::

    # at the start of compose()
    rep = ReportBuilder(video_id=video_id)
    rep.set("duration_s", duration)
    rep.set("scene_count", len(backgrounds))

    # later, after picking music
    rep.set("music_track", mpath.name)
    rep.set("music_ducking_ok", bool(ducked_path))

    # at the end
    rep.flush()  # writes to videos.render_report as JSON

    # from anywhere, even a different process:
    report = get_report(video_id)
    if not report.get("music_ducking_ok"):
        ...
"""
from __future__ import annotations

import json
from typing import Any

from core.logger import logger


class ReportBuilder:
    """In-memory accumulator for a single video's render report.

    Not thread-safe by design — callers compose serially per video. Multiple
    concurrent renders use one builder each.
    """

    def __init__(self, *, video_id: int) -> None:
        self.video_id = int(video_id)
        self.data: dict[str, Any] = {}

    def set(self, key: str, value: Any) -> None:
        """Store a single field. Overwrites silently — last write wins."""
        self.data[str(key)] = value

    def update(self, **kwargs: Any) -> None:
        """Bulk version of ``set``."""
        for k, v in kwargs.items():
            self.data[str(k)] = v

    def increment(self, key: str, by: int = 1) -> None:
        """Counter-style field, useful for SFX counts."""
        cur = int(self.data.get(key, 0) or 0)
        self.data[str(key)] = cur + int(by)

    def append(self, key: str, value: Any) -> None:
        """List-style field, useful for collected warnings or track names."""
        lst = self.data.get(key)
        if not isinstance(lst, list):
            lst = []
        lst.append(value)
        self.data[str(key)] = lst

    def to_json(self) -> str:
        try:
            return json.dumps(self.data, ensure_ascii=False, default=str)
        except Exception as e:
            logger.debug(f"render_report: serialize failed ({e}); falling back to repr")
            return json.dumps({"_serialize_error": repr(e), "_keys": list(self.data.keys())})

    def flush(self) -> bool:
        """Persist to ``videos.render_report``. Best-effort — never raises.

        Returns True if written, False if the DB layer wasn't reachable.
        """
        try:
            from core.db import db
            from core.models import Video
            payload = self.to_json()
            with db.get_session() as s:
                v = s.query(Video).filter(Video.id == self.video_id).first()
                if v is None:
                    logger.debug(f"render_report: video {self.video_id} not in DB; skipping flush")
                    return False
                v.render_report = payload
                s.commit()
            return True
        except Exception as e:
            logger.warning(f"render_report: flush failed for video {self.video_id} ({e})")
            return False


def get_report(video_id: int) -> dict[str, Any]:
    """Read a previously-written report. Returns ``{}`` on any failure
    (missing video, no report yet, malformed JSON, DB unreachable)."""
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            row = s.query(Video.render_report).filter(Video.id == int(video_id)).first()
        if not row or not row[0]:
            return {}
        return json.loads(row[0])
    except Exception as e:
        logger.debug(f"render_report: get failed for video {video_id} ({e})")
        return {}
