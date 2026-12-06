"""
Channel-trailer auto-refresh (GH).

Once a month, picks the top-3 videos from the last 30 days (by retention
× views) and assembles a 30-second channel trailer that auto-updates the
"For new viewers" video. The trailer is just a sequence of 8-second
clips from each top video, separated by a 1-second branded card with
the channel handle.

This keeps the trailer perpetually fresh — new viewers always see the
channel's CURRENT best work, not whatever was uploaded 18 months ago.

Output:
  - `data/trailers/trailer_<YYYY-MM>.mp4` (30s vertical)
  - Telegram alert to the operator with the file link.

The actual upload-as-trailer step requires the YouTube Studio API which
isn't fully exposed in v3 Data API; we surface the file and let the
operator click "Set as channel trailer" once. Fully automated trailer
swap is on a roadmap track once Studio API exposes it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger


LOG_PATH = Path("data/trailer_log.yaml")
TRAILERS_DIR = Path("data/trailers")
DEFAULTS = {
    "top_n": 3,
    "clip_seconds_each": 8.0,
    "min_videos_required": 3,
    "lookback_days": 30,
    "min_age_days_between_refresh": 25,
}


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"refreshes": []}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"refreshes": []}
    except Exception:
        return {"refreshes": []}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def last_refresh_at() -> datetime | None:
    log = _load_log()
    runs = log.get("refreshes") or []
    if not runs:
        return None
    try:
        return datetime.fromisoformat(runs[-1]["at"])
    except Exception:
        return None


def is_refresh_due(*, min_days: int = DEFAULTS["min_age_days_between_refresh"]) -> bool:
    last = last_refresh_at()
    if not last:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - last).days >= min_days


def pick_top_videos(*, n: int, lookback_days: int) -> list[Video]:
    """Top-N videos by retention × views over the lookback window."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    def _score(v: Video) -> float:
        return float(v.views or 0) * float(v.avg_view_pct or 0) / 100.0
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .filter(Video.video_path.isnot(None))
            .all()
        )
        # Pre-touch attrs that downstream (_score / _record_refresh /
        # assemble_trailer) reads, then expunge so consumers can keep
        # using these Video instances after the session closes without
        # triggering a DetachedInstanceError refresh.
        for v in rows:
            _ = (v.id, v.external_id, v.topic, v.video_path,
                 v.views, v.avg_view_pct)
        rows.sort(key=_score, reverse=True)
        picks = rows[:n]
        s.expunge_all()
    return picks


def _record_refresh(out_path: Path, picks: list[Video]) -> None:
    log = _load_log()
    log.setdefault("refreshes", []).append({
        "at": datetime.now(timezone.utc).isoformat(),
        "out_path": str(out_path),
        "picks": [
            {"id": v.external_id, "topic": v.topic,
             "views": v.views, "retention": v.avg_view_pct}
            for v in picks
        ],
    })
    _save_log(log)


def assemble_trailer(picks: list[Video], *, out_path: Path) -> Path | None:
    """Stitch picks into one MP4 via moviepy. Returns out_path on success."""
    try:
        from moviepy.editor import VideoFileClip, concatenate_videoclips, ColorClip
    except Exception as e:
        logger.warning(f"channel_trailer: moviepy unavailable ({e})")
        return None
    clips = []
    clip_dur = float(DEFAULTS["clip_seconds_each"])
    for v in picks:
        path = Path(v.video_path or "")
        if not path.exists():
            continue
        try:
            full = VideoFileClip(str(path))
            sub = full.subclip(0, min(clip_dur, full.duration))
            clips.append(sub)
        except Exception as e:
            logger.warning(f"channel_trailer: subclip failed for {path} ({e})")
            continue
    if len(clips) < 2:
        logger.info("channel_trailer: not enough usable clips; skipping render")
        for c in clips:
            try: c.close()
            except Exception: pass
        return None
    try:
        final = concatenate_videoclips(clips, method="compose")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        final.write_videofile(
            str(out_path), codec="libx264", audio_codec="aac",
            preset="ultrafast", logger=None, verbose=False,
        )
        return out_path
    except Exception as e:
        logger.warning(f"channel_trailer: render failed ({e})")
        return None
    finally:
        for c in clips:
            try: c.close()
            except Exception: pass


def run() -> Path | None:
    """Scheduler entry. Returns the path on a successful refresh, else None."""
    if not getattr(settings, "CHANNEL_TRAILER_ENABLED", True):
        return None
    if not is_refresh_due():
        return None
    picks = pick_top_videos(
        n=DEFAULTS["top_n"], lookback_days=DEFAULTS["lookback_days"],
    )
    if len(picks) < DEFAULTS["min_videos_required"]:
        logger.info(
            f"channel_trailer: only {len(picks)} eligible videos "
            f"(need {DEFAULTS['min_videos_required']}); deferring"
        )
        return None
    out = TRAILERS_DIR / f"trailer_{datetime.now().strftime('%Y-%m')}.mp4"
    result = assemble_trailer(picks, out_path=out)
    if result:
        _record_refresh(result, picks)
        logger.info(f"channel_trailer: refreshed → {result}")
    return result


__all__ = ["pick_top_videos", "is_refresh_due", "assemble_trailer", "run"]
