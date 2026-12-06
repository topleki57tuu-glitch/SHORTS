"""
Speed ramps via freeze-frame trick.

True playback-speed manipulation in moviepy is heavy (re-encode, audio
desync). Instead we use the freeze-frame technique that viral editors
favour: at the ramp moment we **layer a still frame on top of the moving
B-roll** for ~0.25s. Audio plays through unchanged; the visual reads as
"time stops, voice continues" — a very strong attention anchor.

Ramp timestamps are derived from:
  - number-callout positions (re-using core.number_callout regex),
  - retention danger zones (a hair before each — same anchor as ZZ).

Frozen frame is sampled from the existing scene at the ramp time and
slightly zoom-punched (1.0 → 1.06) over the freeze duration so the
moment feels weighty rather than flat.
"""
from __future__ import annotations

import re
from typing import Iterable

import numpy as np

from core.logger import logger


DEFAULT_RAMP_DURATION_S = 0.25
MIN_GAP_S = 1.5
MAX_RAMPS = 3


# --------------- timestamp picking ---------------

def find_ramp_seconds(
    *, script: str, words: list[dict],
    duration_s: float, retention_zones: list | None = None,
    max_ramps: int = MAX_RAMPS,
) -> list[float]:
    """Return ramp anchor timestamps (sorted, with MIN_GAP enforced)."""
    if duration_s <= 0:
        return []
    candidates: list[float] = []
    # Number callouts.
    try:
        from core.number_callout import find_numbers, match_number_to_word
        if script and words:
            for tok in find_numbers(script):
                idx = match_number_to_word(tok, words)
                if idx is None:
                    continue
                try:
                    t = float(words[idx].get("start", 0.0))
                except Exception:
                    continue
                if 0.5 < t < duration_s - 0.5:
                    candidates.append(round(t, 2))
    except Exception as e:
        logger.debug(f"speed_ramp: number probe failed ({e})")
    # Retention zones (one ramp slightly before each).
    for z in (retention_zones or []):
        try:
            start = float(z[0])
        except Exception:
            continue
        t = max(0.5, start - 0.05)
        if t < duration_s - 0.5:
            candidates.append(round(t, 2))
    if not candidates:
        return []
    candidates.sort()
    # Enforce MIN_GAP_S between successive ramps.
    out: list[float] = []
    for t in candidates:
        if out and (t - out[-1]) < MIN_GAP_S:
            continue
        out.append(t)
        if len(out) >= max_ramps:
            break
    return out


# --------------- moviepy wrapper ---------------

def _zoom_punch(frame: np.ndarray, scale: float) -> np.ndarray:
    """Crop+stretch zoom around centre. scale=1 → no-op."""
    if frame is None or scale <= 1.0001:
        return frame
    h, w = frame.shape[:2]
    new_h = max(1, int(h / scale))
    new_w = max(1, int(w / scale))
    y0 = (h - new_h) // 2
    x0 = (w - new_w) // 2
    crop = frame[y0:y0 + new_h, x0:x0 + new_w]
    yy = np.linspace(0, crop.shape[0] - 1, h).astype(np.int32)
    xx = np.linspace(0, crop.shape[1] - 1, w).astype(np.int32)
    return crop[yy[:, None], xx[None, :]]


def build_overlays(
    *, ImageClip, bg_clip, width: int, height: int, duration_s: float,
    seconds: Iterable[float], ramp_dur: float = DEFAULT_RAMP_DURATION_S,
):
    """Build freeze-frame overlay clips for each ramp moment.

    `bg_clip` must support `.get_frame(t)` (i.e. be a moviepy clip already
    placed on the timeline). Returns a list of ImageClips ready to be
    layered on top of the bg.
    """
    seconds = [float(s) for s in (seconds or []) if s is not None]
    if not seconds:
        return []
    out = []
    for t in seconds:
        if t >= duration_s - 0.1:
            continue
        try:
            base_frame = bg_clip.get_frame(min(t, duration_s - 0.05))
        except Exception as e:
            logger.debug(f"speed_ramp: get_frame failed at {t} ({e})")
            continue
        if base_frame is None:
            continue
        # During the freeze, slowly zoom 1.0 → 1.06 to add weight.
        try:
            n_steps = 4
            step_dur = ramp_dur / n_steps
            for i in range(n_steps):
                u = (i + 1) / n_steps
                scale = 1.0 + 0.06 * u
                f = _zoom_punch(np.asarray(base_frame, dtype=np.uint8), scale)
                clip = (
                    ImageClip(f)
                    .set_start(t + i * step_dur)
                    .set_duration(step_dur)
                )
                out.append(clip)
        except Exception as e:
            logger.debug(f"speed_ramp: clip build failed at {t} ({e})")
    if out:
        logger.info(
            f"speed_ramp: placed {len(seconds)} freeze-frames at {seconds}"
        )
    return out
