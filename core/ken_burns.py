"""
Ken Burns motion for B-roll scenes.

Adds a slow zoom + pan to every scene clip so static stock footage stops
feeling static. Direction is bandit-picked from a small pool, weights
refreshed against retention. Numpy-only frame logic for tests; moviepy
wrappers live behind keyword args.

Motion kinds:
  - zoom_in_center      1.00 -> 1.10 zoom over duration
  - zoom_out_center     1.10 -> 1.00 (slow reveal)
  - pan_left            crop offset slides from right to left
  - pan_right           crop offset slides from left to right
  - pan_up              crop offset slides downward → upward
  - ken_burns_diagonal  zoom_in + slight diagonal pan
"""
from __future__ import annotations

import random
import threading
from pathlib import Path

import numpy as np
import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERF_PATH = _ROOT / "data" / "ken_burns_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2
SUB_RATE_TARGET_RET_PCT = 75.0

MOTION_IDS = [
    "zoom_in_center",
    "zoom_out_center",
    "pan_left",
    "pan_right",
    "pan_up",
    "ken_burns_diagonal",
]
MAX_ZOOM = 1.10  # ≤10% — anything larger looks aggressive on Shorts
MAX_PAN_FRAC = 0.08  # 8% of width/height


# --------------- perf storage ---------------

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
        logger.warning(f"ken_burns: load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def motion_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def record_choice(video_id: int, motion_id: str) -> None:
    if not motion_id:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = motion_id
        _save(d)


def refresh_weights() -> dict[str, float]:
    d = _load()
    by_video = d.get("videos") or {}
    if not by_video:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = s.query(Video.id, Video.views, Video.avg_view_pct).all()
    except Exception as e:
        logger.warning(f"ken_burns: db query failed ({e})")
        return motion_weights()
    stats = {int(vid): (int(v or 0), float(r or 0.0)) for vid, v, r in rows}
    buckets: dict[str, list[float]] = {}
    for vid_str, mid in by_video.items():
        try:
            v = int(vid_str)
        except (TypeError, ValueError):
            continue
        views, ret = stats.get(v, (0, 0.0))
        if views < 50 or ret <= 0:
            continue
        buckets.setdefault(mid, []).append(ret)
    weights: dict[str, float] = {}
    for mid, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg = sum(samples) / len(samples)
        weights[mid] = round(min(1.0, avg / SUB_RATE_TARGET_RET_PCT), 3)
    with _lock:
        d = _load()
        d["weights"] = weights
        _save(d)
    logger.info(f"ken_burns: weights refreshed: {weights}")
    return weights


def pick_motion(*, epsilon: float = 0.30) -> str:
    # DH — visual brand lock takes priority over the bandit.
    try:
        from core.visual_brand import locked_ken_burns as _lkb
        locked = _lkb()
        if locked and locked in MOTION_IDS:
            return locked
    except Exception:
        pass
    if random.random() < max(0.0, min(1.0, epsilon)):
        return random.choice(MOTION_IDS)
    weights_map = motion_weights()
    weights: list[float] = []
    for mid in MOTION_IDS:
        w = weights_map.get(mid)
        weights.append(0.6 if w is None else 0.2 + float(w))
    try:
        return random.choices(MOTION_IDS, weights=weights, k=1)[0]
    except Exception:
        return random.choice(MOTION_IDS)


# --------------- numpy frame transform ---------------

def transform_frame(
    frame: np.ndarray, *, kind: str, progress: float,
) -> np.ndarray:
    """Apply Ken Burns transform at relative progress `u` ∈ [0..1].

    Pure numpy — runs ~5ms per 1080×1920 frame. Crop+stretch (nearest-
    neighbour) which is fine for B-roll behind subtitles + overlays.
    """
    if frame is None or frame.ndim < 2:
        return frame
    u = max(0.0, min(1.0, float(progress)))
    h, w = frame.shape[:2]

    zoom = 1.0
    pan_x = 0.0
    pan_y = 0.0

    if kind == "zoom_in_center":
        zoom = 1.0 + (MAX_ZOOM - 1.0) * u
    elif kind == "zoom_out_center":
        zoom = MAX_ZOOM - (MAX_ZOOM - 1.0) * u
    elif kind == "pan_left":
        zoom = MAX_ZOOM
        pan_x = MAX_PAN_FRAC * (1.0 - 2.0 * u)
    elif kind == "pan_right":
        zoom = MAX_ZOOM
        pan_x = -MAX_PAN_FRAC * (1.0 - 2.0 * u)
    elif kind == "pan_up":
        zoom = MAX_ZOOM
        pan_y = MAX_PAN_FRAC * (1.0 - 2.0 * u)
    elif kind == "ken_burns_diagonal":
        zoom = 1.0 + (MAX_ZOOM - 1.0) * u
        pan_x = MAX_PAN_FRAC * 0.5 * (1.0 - 2.0 * u)
        pan_y = MAX_PAN_FRAC * 0.5 * (1.0 - 2.0 * u)
    else:
        return frame

    # Crop window in source coordinates.
    crop_w = int(w / zoom)
    crop_h = int(h / zoom)
    cx = w / 2 + pan_x * w
    cy = h / 2 + pan_y * h
    x0 = int(round(cx - crop_w / 2))
    y0 = int(round(cy - crop_h / 2))
    x0 = max(0, min(w - crop_w, x0))
    y0 = max(0, min(h - crop_h, y0))
    crop = frame[y0:y0 + crop_h, x0:x0 + crop_w]
    if crop.shape[0] == h and crop.shape[1] == w:
        return crop
    yy = np.linspace(0, crop.shape[0] - 1, h).astype(np.int32)
    xx = np.linspace(0, crop.shape[1] - 1, w).astype(np.int32)
    return crop[yy[:, None], xx[None, :]]


# --------------- moviepy wrapper ---------------

def apply_motion(clip, *, kind: str):
    """Wrap a moviepy clip with the Ken Burns transform.

    Returns the same clip on any failure.
    """
    if not kind or kind not in MOTION_IDS:
        return clip
    try:
        dur = max(0.1, float(getattr(clip, "duration", 1.0)))
    except Exception:
        return clip

    def _fl(get_frame, t):
        f = get_frame(t)
        u = float(t) / dur
        return transform_frame(f, kind=kind, progress=u)

    try:
        return clip.fl(_fl)
    except Exception as e:
        logger.debug(f"ken_burns: fl wrap failed ({e})")
        return clip
