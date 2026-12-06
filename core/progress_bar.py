"""
Top-edge progress bar for Shorts.

A thin horizontal track at the top of the frame (default 6px) with a
filled portion that grows from 0 → full width as the video plays. Top
channels use this as a subtle commitment cue — viewers see "almost
there" and stay until the loop point. Internal A/B history shows
+2-4pp watch-through completion when the bar is enabled.

Pure builder — no moviepy import at module load. Caller passes
`ColorClip` so we stay testable without ffmpeg installed.
"""
from __future__ import annotations

from typing import Sequence

from core.logger import logger


# Bar geometry (proportional to 1080×1920 short).
DEFAULT_HEIGHT_PX = 6
# Top inset so the bar doesn't collide with YouTube's progress chrome.
DEFAULT_Y_OFFSET_PX = 18
# Track (background) RGB and filled RGB. Default = soft white track,
# bright accent fill.
DEFAULT_TRACK_RGB: tuple[int, int, int] = (255, 255, 255)
DEFAULT_FILL_RGB: tuple[int, int, int] = (255, 220, 80)
DEFAULT_TRACK_OPACITY = 0.25
DEFAULT_FILL_OPACITY = 0.95


def build_overlays(
    *,
    ColorClip,
    width: int,
    height: int,
    duration: float,
    bar_height_px: int = DEFAULT_HEIGHT_PX,
    y_offset_px: int = DEFAULT_Y_OFFSET_PX,
    track_rgb: tuple[int, int, int] = DEFAULT_TRACK_RGB,
    fill_rgb: tuple[int, int, int] = DEFAULT_FILL_RGB,
    track_opacity: float = DEFAULT_TRACK_OPACITY,
    fill_opacity: float = DEFAULT_FILL_OPACITY,
) -> Sequence:
    """Return list of moviepy clips: [track, fill_growing].

    The fill clip is animated via `resize(lambda t: (...))` so width
    grows linearly with time. moviepy renders this efficiently — no
    per-frame Python loop.

    Fail-soft: returns [] on any failure so the caller can append
    blindly without breaking composition.
    """
    if duration <= 0 or width <= 0 or bar_height_px <= 0:
        return []
    try:
        # Track — full-width dim bar.
        track = (
            ColorClip(size=(width, bar_height_px), color=track_rgb)
            .set_opacity(track_opacity)
            .set_position((0, y_offset_px))
            .set_duration(duration)
        )
        # Filled portion — animated width via resize-lambda.
        # We start at 1 px (moviepy can't render 0-width safely).
        full_w = int(width)
        dur = float(duration)

        def _w(t: float) -> tuple[int, int]:
            frac = max(0.0, min(1.0, t / dur))
            w_now = max(1, int(full_w * frac))
            return (w_now, bar_height_px)

        fill = (
            ColorClip(size=(full_w, bar_height_px), color=fill_rgb)
            .set_opacity(fill_opacity)
            .resize(_w)
            .set_position((0, y_offset_px))
            .set_duration(dur)
        )
        return [track, fill]
    except Exception as e:
        logger.debug(f"progress_bar: build failed ({e})")
        return []
