"""
Scene-to-scene visual transitions.

Replaces the default "compose"/cut style between B-roll scenes with a
small pool of treatments picked per-video (or per-boundary) by a bandit.

Available kinds:
  - cut          hard cut (legacy default)
  - crossfade    moviepy crossfadein/out (smooth blend)
  - whip_blur    short motion-blur sweep on the OUTGOING tail
  - push_left    incoming clip slides in from the right
  - zoom_punch   outgoing zooms out, incoming zooms in

Each transition has a fixed duration; clips overlap by that amount in
the timeline. Per-video bandit pick is recorded into
`data/transition_perf.yaml`; `refresh_weights()` rescore by retention.
"""
from __future__ import annotations

import random
import threading
from pathlib import Path
from typing import Callable

import numpy as np
import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERF_PATH = _ROOT / "data" / "transition_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2
SUB_RATE_TARGET_RET_PCT = 75.0

TRANSITION_IDS = ["cut", "crossfade", "whip_blur", "push_left", "zoom_punch"]
DEFAULT_DURATION_S = 0.20  # overlap window between clips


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
        logger.warning(f"transitions: load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def transition_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def record_choice(video_id: int, transition_id: str) -> None:
    if not transition_id:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = transition_id
        _save(d)


def refresh_weights() -> dict[str, float]:
    """Recompute per-transition retention bias."""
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
        logger.warning(f"transitions: db query failed ({e})")
        return transition_weights()
    stats = {int(vid): (int(v or 0), float(r or 0.0)) for vid, v, r in rows}
    buckets: dict[str, list[float]] = {}
    for vid_str, t_id in by_video.items():
        try:
            v = int(vid_str)
        except (TypeError, ValueError):
            continue
        views, ret = stats.get(v, (0, 0.0))
        if views < 50 or ret <= 0:
            continue
        buckets.setdefault(t_id, []).append(ret)
    weights: dict[str, float] = {}
    for tid, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg = sum(samples) / len(samples)
        weights[tid] = round(min(1.0, avg / SUB_RATE_TARGET_RET_PCT), 3)
    with _lock:
        d = _load()
        d["weights"] = weights
        _save(d)
    logger.info(f"transitions: weights refreshed: {weights}")
    return weights


def pick_transition(*, epsilon: float = 0.25) -> str:
    """Epsilon-greedy bandit over the transition pool."""
    if random.random() < max(0.0, min(1.0, epsilon)):
        return random.choice(TRANSITION_IDS)
    weights_map = transition_weights()
    weights: list[float] = []
    for tid in TRANSITION_IDS:
        w = weights_map.get(tid)
        weights.append(0.6 if w is None else 0.2 + float(w))
    try:
        return random.choices(TRANSITION_IDS, weights=weights, k=1)[0]
    except Exception:
        return random.choice(TRANSITION_IDS)


# --------------- frame transforms (testable) ---------------

def whip_blur_frame(frame: np.ndarray, intensity: float) -> np.ndarray:
    """Approximate horizontal motion blur via averaging shifted copies.

    `intensity` ∈ [0..1] — 0 returns the original frame, 1 max blur.
    """
    if frame is None or frame.ndim < 2 or intensity <= 0:
        return frame
    intensity = max(0.0, min(1.0, intensity))
    if intensity < 1e-3:
        return frame
    f = frame.astype(np.float32)
    width = f.shape[1]
    max_shift = max(2, int(width * 0.08 * intensity))
    shifts = list(range(-max_shift, max_shift + 1, max(1, max_shift // 4)))
    acc = np.zeros_like(f, dtype=np.float32)
    for s in shifts:
        acc += np.roll(f, s, axis=1)
    acc /= len(shifts)
    return np.clip(acc, 0, 255).astype(frame.dtype)


def zoom_frame(frame: np.ndarray, scale: float) -> np.ndarray:
    """Crop-and-stretch zoom around centre. scale=1 → no-op."""
    if frame is None or scale == 1.0:
        return frame
    h, w = frame.shape[:2]
    if scale > 1.0:
        # Zoom in: crop centre then resize back.
        new_h = int(h / scale)
        new_w = int(w / scale)
        y0 = (h - new_h) // 2
        x0 = (w - new_w) // 2
        crop = frame[y0:y0 + new_h, x0:x0 + new_w]
    else:
        # Zoom out: pad with the edge colour.
        new_h = int(h * scale)
        new_w = int(w * scale)
        y0 = (h - new_h) // 2
        x0 = (w - new_w) // 2
        pad = np.zeros_like(frame)
        pad[y0:y0 + new_h, x0:x0 + new_w] = _resize_simple(frame, new_w, new_h)
        return pad
    return _resize_simple(crop, w, h)


def _resize_simple(frame: np.ndarray, w: int, h: int) -> np.ndarray:
    """Nearest-neighbour resize without external deps. Cheap, fine for fx."""
    src_h, src_w = frame.shape[:2]
    if src_h == h and src_w == w:
        return frame
    yy = (np.linspace(0, src_h - 1, h)).astype(np.int32)
    xx = (np.linspace(0, src_w - 1, w)).astype(np.int32)
    return frame[yy[:, None], xx[None, :]]


# --------------- moviepy decorators ---------------

def apply_transition(
    out_clip, in_clip, *, kind: str, dur: float = DEFAULT_DURATION_S,
):
    """Return (decorated_out, decorated_in) for the specified transition.

    Both clips remain otherwise untouched; the composer is responsible for
    placing `in_clip` to start at `out_clip.end - dur` so the overlap is
    actually visible.
    """
    if kind == "cut" or dur <= 0:
        return out_clip, in_clip

    if kind == "crossfade":
        try:
            return out_clip, in_clip.crossfadein(dur)
        except Exception:
            return out_clip, in_clip

    if kind == "whip_blur":
        # Apply increasing blur to the LAST `dur` seconds of out_clip.
        try:
            tail_start = max(0.0, out_clip.duration - dur)

            def _fl(get_frame, t):
                f = get_frame(t)
                if t < tail_start:
                    return f
                u = (t - tail_start) / max(1e-3, dur)
                return whip_blur_frame(f, intensity=min(1.0, u))

            decorated_out = out_clip.fl(_fl)
            return decorated_out, in_clip.crossfadein(min(dur, 0.08))
        except Exception:
            return out_clip, in_clip

    if kind == "push_left":
        try:
            # Position in_clip starting fully off-screen to the right and
            # interpolating to centre over `dur`. Composer must use a
            # CompositeVideoClip for this to be visible — fallback: crossfade.
            w = getattr(in_clip, "w", None) or getattr(in_clip, "size", (1080, 1920))[0]
            in_clip = in_clip.set_position(
                lambda t, _w=w, _d=dur: (
                    int(_w * max(0.0, 1.0 - t / max(1e-3, _d))) if t < _d else 0,
                    "center",
                )
            )
            return out_clip, in_clip
        except Exception:
            return out_clip, in_clip.crossfadein(dur)

    if kind == "zoom_punch":
        try:
            tail_start = max(0.0, out_clip.duration - dur)

            def _fl_out(get_frame, t):
                f = get_frame(t)
                if t < tail_start:
                    return f
                u = (t - tail_start) / max(1e-3, dur)
                # 1.0 → 1.18 zoom-in on the way out.
                return zoom_frame(f, scale=1.0 + 0.18 * u)

            def _fl_in(get_frame, t):
                f = get_frame(t)
                if t > dur:
                    return f
                u = t / max(1e-3, dur)
                # 1.18 → 1.0 zoom-in punch on incoming.
                return zoom_frame(f, scale=1.0 + 0.18 * (1.0 - u))

            return out_clip.fl(_fl_out), in_clip.fl(_fl_in)
        except Exception:
            return out_clip, in_clip.crossfadein(dur)

    return out_clip, in_clip


def assemble_with_transitions(
    scene_clips: list, *, kind: str, dur: float = DEFAULT_DURATION_S,
    concatenate_videoclips=None,
):
    """Stitch scenes with the chosen transition.

    For now we keep the surface compatible with the existing composer call:
    we apply the transition decorator to each adjacent pair, then call
    `concatenate_videoclips(method="compose")`. The overlap is created via
    the per-pair decoration; for `push_left` a CompositeVideoClip would be
    more accurate but we accept the slight visual-inaccuracy in exchange
    for staying inside the existing composer plumbing.
    """
    if not scene_clips or concatenate_videoclips is None:
        return None
    if len(scene_clips) == 1:
        return scene_clips[0]
    decorated = [scene_clips[0]]
    for i in range(1, len(scene_clips)):
        out_c = decorated[-1]
        in_c = scene_clips[i]
        new_out, new_in = apply_transition(out_c, in_c, kind=kind, dur=dur)
        decorated[-1] = new_out
        decorated.append(new_in)
    return concatenate_videoclips(decorated, method="compose")
