"""
Pattern-interrupt overlays at retention-dip seconds.

`retention_curve.aggregate_recent_zones` returns the seconds where THIS
channel consistently loses viewers. This module renders a brief (60-100ms)
visual disruption — RGB-glitch / inverted flash / bright accent strip —
positioned exactly on those seconds, so when a viewer's thumb is starting
to swipe, the screen yells back at them.

Two interrupt styles, picked at random per-zone:
  - `glitch`   — three RGB-shifted copies of a noise pattern
  - `flash`    — solid saturated frame for one frame
The composer concatenates these short ImageClips into the layer stack at
the precise start time.

Falls back silently when no danger zones are known (cold-start channel)
or analytics scope isn't granted — `build_overlays` returns an empty list.
"""
from __future__ import annotations

import random
from pathlib import Path

import numpy as np
from PIL import Image

from core.logger import logger


# Each interrupt is short enough to feel like a glitch, not a cut.
DEFAULT_INTERRUPT_S = 0.08
MAX_INTERRUPTS = 3            # never more than 3 per video — no seizure mode
ZONE_PADDING_S = 0.0
FLASH_PALETTE = [
    (255, 60, 60), (255, 215, 0), (16, 185, 129),
    (37, 99, 235), (236, 72, 153),
]


def _render_flash(width: int, height: int) -> np.ndarray:
    bg = random.choice(FLASH_PALETTE)
    img = Image.new("RGB", (width, height), bg)
    return np.array(img)


def _render_glitch(width: int, height: int, seed: int = 0) -> np.ndarray:
    """Three RGB-shifted noise bands. Each channel offset by a few pixels."""
    rng = np.random.default_rng(seed or random.randint(0, 1 << 30))
    base = rng.integers(0, 256, size=(height, width), dtype=np.uint8)
    # Heavy contrast for visible "glitch" feel.
    base = np.clip(base.astype(np.int16) * 2 - 200, 0, 255).astype(np.uint8)
    out = np.zeros((height, width, 3), dtype=np.uint8)
    out[..., 0] = np.roll(base, 6, axis=1)
    out[..., 1] = base
    out[..., 2] = np.roll(base, -6, axis=1)
    return out


def render_interrupt(style: str, width: int, height: int) -> np.ndarray:
    if style == "glitch":
        return _render_glitch(width, height)
    return _render_flash(width, height)


def pick_interrupt_seconds(
    zones: list, *, video_duration_s: float,
    max_interrupts: int = MAX_INTERRUPTS,
    grid_spacing_s: float | None = None,
) -> list[float]:
    """Convert retention zones into a sorted list of interrupt start seconds.

    Each zone looks like (start_s, end_s, hits) (from
    `retention_curve.aggregate_recent_zones`). We anchor the interrupt at
    `start_s + 0.1` (just before the drop is observed) and clip into the
    valid video range. Capped to `max_interrupts`.

    DB — when `grid_spacing_s` is set AND zones produce fewer interrupts
    than the grid would, we fill the gap with a guaranteed time grid
    (every N seconds). Critical for cold-start channels with no learned
    retention zones yet — gives the algorithm-pleasing "every 4-5s
    something snaps" cadence regardless of analytics.
    """
    if video_duration_s <= 0:
        return []
    seconds: list[float] = []
    for z in (zones or []):
        try:
            start = float(z[0])
        except (TypeError, ValueError, IndexError):
            continue
        t = max(0.0, start + 0.1) + ZONE_PADDING_S
        if t >= video_duration_s - 0.3:
            continue
        seconds.append(round(t, 2))
    if grid_spacing_s and grid_spacing_s > 0:
        grid: list[float] = []
        t = float(grid_spacing_s)
        while t < video_duration_s - 0.5:
            grid.append(round(t, 2))
            t += grid_spacing_s
        # Merge: existing zone-based wins ties, but grid points fill empty
        # space (>= 1.5s away from any existing).
        merged = list(seconds)
        for g in grid:
            if all(abs(g - s) >= 1.5 for s in merged):
                merged.append(g)
        seconds = merged
    seconds = sorted(set(seconds))[:max_interrupts]
    return seconds


_UNSET = object()


def build_overlays(
    *, ImageClip, width: int, height: int,
    duration_s: float, interrupt_dur: float = DEFAULT_INTERRUPT_S,
    zones: list | None = None,
    grid_spacing_s=_UNSET,
):
    """Return a list of moviepy ImageClip overlays for the chosen seconds.

    Caller is responsible for adding these to the layer stack BEFORE the
    final CompositeVideoClip. Pure-numpy fallback path lets the module be
    importable even when moviepy is unavailable in tests; we just return [].
    """
    if zones is None:
        try:
            from core.retention_curve import _load_cache
            cache = _load_cache()
            zones = list((cache.get("zones") or {}).get("common_zones") or [])
        except Exception as e:
            logger.debug(f"pattern_interrupt: zones load failed ({e})")
            zones = []
    if grid_spacing_s is _UNSET:
        grid_s = None
        try:
            from config import settings as _s
            if getattr(_s, "PATTERN_INTERRUPT_TIME_GRID_ENABLED", True):
                grid_s = float(getattr(_s, "PATTERN_INTERRUPT_GRID_S", 4.5))
        except Exception:
            grid_s = 4.5
    else:
        grid_s = grid_spacing_s
    seconds = pick_interrupt_seconds(
        zones, video_duration_s=duration_s, grid_spacing_s=grid_s,
    )
    if not seconds:
        return []
    clips = []
    styles = ("glitch", "flash")
    for i, t in enumerate(seconds):
        style = styles[i % 2]
        frame = render_interrupt(style, width, height)
        d = min(interrupt_dur, max(0.04, duration_s - t - 0.02))
        try:
            clip = ImageClip(frame).set_start(t).set_duration(d)
            try:
                clip = clip.set_opacity(0.85)
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"pattern_interrupt: clip build failed at t={t} ({e})")
    if clips:
        logger.info(
            f"pattern_interrupt: placed {len(clips)} interrupts at "
            f"{seconds} (styles=alternating glitch/flash)"
        )
    return clips
