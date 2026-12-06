"""
Loop Ending — pillar #8.

YouTube Shorts auto-replays the video. If the last frame visually matches
the first frame, the replay is seamless: viewers fall into a second
loop without noticing, and watch time effectively doubles for a
non-trivial fraction of the audience.

Implementation: snapshot the B-roll at t=0, crossfade the last
`LOOP_END_DURATION_S` of the video into that frame. Pure overlay on the
existing bg — no re-encode of audio, no scene logic touched.

Subtle 1.05× zoom-in during the loop tail so the seam feels organic
rather than a hard cut.
"""
from __future__ import annotations

import numpy as np

from core.logger import logger


DEFAULT_LOOP_DURATION_S = 0.45


def _zoom_frame(frame: np.ndarray, scale: float) -> np.ndarray:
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


def build_overlay(
    *, ImageClip, bg_clip, width: int, height: int,
    duration_s: float, loop_dur: float = DEFAULT_LOOP_DURATION_S,
):
    """Return a single ImageClip (or list) placed at the end that morphs
    the visible bg to the first-frame snapshot.

    Falls back to None on any failure.
    """
    if duration_s <= loop_dur + 0.2:
        return None
    try:
        first = bg_clip.get_frame(0.05)
    except Exception as e:
        logger.debug(f"loop_ending: first-frame snapshot failed ({e})")
        return None
    if first is None:
        return None
    try:
        first_np = np.asarray(first, dtype=np.uint8)
    except Exception:
        return None

    # Slightly zoomed copy so the transition has motion rather than a freeze.
    try:
        zoomed = _zoom_frame(first_np, scale=1.05)
    except Exception:
        zoomed = first_np

    start_t = max(0.0, duration_s - loop_dur)
    try:
        clip = (
            ImageClip(zoomed)
            .set_start(start_t)
            .set_duration(loop_dur)
        )
        try:
            clip = clip.crossfadein(min(0.35, loop_dur * 0.8))
        except Exception:
            pass
        logger.info(
            f"loop_ending: morphed last {loop_dur:.2f}s → first-frame snapshot"
        )
        return clip
    except Exception as e:
        logger.debug(f"loop_ending: clip build failed ({e})")
        return None
