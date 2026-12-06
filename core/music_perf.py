"""
Per-track music performance learning.

Records which background-music file each video used, then periodically
correlates that with the video's `avg_view_pct` (populated by
`analytics_persist`) to derive a per-track retention weight. `music_mood`
multiplies its random pick by these weights so winning tracks surface
more often inside the matched genre.

Why this matters: trending Shorts ride well-performing audio. We can't
copy YouTube's actual trending-sound ranking (no public API for it), but
we can learn which of OUR Pixabay tracks correlate with longer watch
times on our channel and keep gravitating toward them. Combined with a
small recency bonus for tracks we haven't used yet, this stops the
pipeline from fatiguing on the same 3 hot tracks forever.

Storage: `data/music_perf.yaml`:
    videos:
      "42": "absolutesound_corporate_music_2.mp3"
    weights:               # 0..1 normalised retention
      "absolutesound_corporate_music_2.mp3": 0.71
    detail:
      "absolutesound_corporate_music_2.mp3":
        retention_pct: 71.4
        videos: 4
"""
from __future__ import annotations

import threading
from pathlib import Path

import yaml

from core.db import db
from core.logger import logger
from core.models import Video


PERF_PATH = Path(__file__).resolve().parent.parent / "data" / "music_perf.yaml"
MIN_SAMPLES = 2          # need at least N videos before we trust a track's score
NEW_TRACK_WEIGHT = 0.65  # untried tracks get a moderate weight to ensure rotation
_lock = threading.Lock()


def _load() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}, "detail": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("videos", {})
        data.setdefault("weights", {})
        data.setdefault("detail", {})
        return data
    except Exception as e:
        logger.warning(f"music_perf load failed ({e})")
        return {"videos": {}, "weights": {}, "detail": {}}


def _save(data: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def record_track(video_id: int, track_name: str) -> None:
    """Persist the music track used for a given video.

    Idempotent — called once per render. The track_name is the basename
    only (no path) so it survives moves of `assets/music/`.
    """
    if not track_name:
        return
    name = Path(track_name).name
    with _lock:
        data = _load()
        data["videos"][str(video_id)] = name
        _save(data)


def refresh_weights() -> dict[str, float]:
    """Recompute per-track average retention. 0..1 (1.0 = 100% retention).

    Tracks with fewer than MIN_SAMPLES samples are omitted so a single
    high-retention video doesn't lock us into one track forever.
    """
    data = _load()
    by_video = data.get("videos") or {}
    if not by_video:
        return {}

    with db.get_session() as session:
        rows = (
            session.query(Video.id, Video.avg_view_pct)
            .filter(Video.avg_view_pct.isnot(None))
            .all()
        )
    pct_by_id = {str(vid): float(pct) for vid, pct in rows if pct is not None}
    if not pct_by_id:
        return {}

    by_track: dict[str, list[float]] = {}
    for vid_str, track in by_video.items():
        if vid_str in pct_by_id and track:
            by_track.setdefault(track, []).append(pct_by_id[vid_str])

    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for track, pcts in by_track.items():
        if len(pcts) < MIN_SAMPLES:
            continue
        avg = sum(pcts) / len(pcts)
        weights[track] = max(0.0, min(1.0, avg / 100.0))
        detail[track] = {"retention_pct": round(avg, 1), "videos": len(pcts)}

    with _lock:
        data = _load()
        data["weights"] = weights
        data["detail"] = detail
        _save(data)

    if weights:
        top = sorted(weights.items(), key=lambda x: x[1], reverse=True)[:3]
        logger.info(f"music_perf: refreshed {len(weights)} weighted tracks; top: {top}")
    return weights


def track_weights() -> dict[str, float]:
    """Return cached weights map; tracks with no data get NEW_TRACK_WEIGHT
    when looked up via :func:`weight_for`. Bare lookup returns only known.
    """
    return _load().get("weights", {}) or {}


def weight_for(track_name: str) -> float:
    """Convenient lookup with a fallback for never-tried tracks."""
    if not track_name:
        return NEW_TRACK_WEIGHT
    return track_weights().get(Path(track_name).name, NEW_TRACK_WEIGHT)


def recent_tracks(n: int = 10) -> list[str]:
    """Return basenames of the last ``n`` tracks used (most-recent first).

    The bandit-weighted picker in ``music_mood.pick_music`` was producing
    same-track-three-times-in-a-row outputs because once a track scored
    high on retention it dominated the weighted-random forever. Pairing
    the bandit weight with a recency penalty fixes that without
    sacrificing the high-performer bias.

    Order is determined by integer parse of the video_id key — videos
    are inserted by ``record_track`` keyed on ``str(video.id)`` and our
    ids are monotonic, so a desc sort by int gives chronological order.
    Non-integer keys (legacy / hand-edited entries) sink to the bottom.
    """
    if n <= 0:
        return []
    data = _load()
    by_video = data.get("videos") or {}
    if not by_video:
        return []

    def _vid_sort_key(k: str) -> int:
        try:
            return int(k)
        except (TypeError, ValueError):
            return -1

    ordered = sorted(by_video.items(), key=lambda kv: _vid_sort_key(kv[0]), reverse=True)
    out: list[str] = []
    for _vid, track in ordered:
        if track and track not in out:
            out.append(track)
            if len(out) >= n:
                break
    return out
