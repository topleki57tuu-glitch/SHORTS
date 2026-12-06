"""
Impact-frame overlays.

A 0.10s full-screen flash (light blast + radial speed-lines) painted at
selected high-energy moments in the timeline. Inspired by the
'frozen-frame impact' beats common in viral TikTok edits.

We fire at most a handful of these per video — the value is in
punctuating a cut, not flooding the eye. Default placements:

  - Right after the hook zone closes (~ ``hook_dur``).
  - On each scene boundary that ALSO coincides with a music beat
    (beat-aware). We don't flash on plain visual cuts because those
    already have transition animations.
  - Just before the outro card opens.

All flash placements respect ``skip_windows`` so an impact frame can't
land on top of the hook card / outro stack.

Pure PIL renderer + caller-provided ``ImageClip`` factory — same
convention as ``number_callout`` and ``image_cutaway``. The module
imports cleanly without moviepy so tests run without it.
"""
from __future__ import annotations

import math
import random
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from core.logger import logger


DEFAULT_FLASH_DUR_S = 0.10
DEFAULT_MAX_PER_VIDEO = 3
DEFAULT_MIN_GAP_S = 2.0


# --------------- rendering ---------------

def render_flash_frame(
    *,
    width: int,
    height: int,
    intensity: float = 0.85,
    speedlines: int = 14,
    seed: int = 0,
) -> np.ndarray:
    """Full-screen RGBA flash + radial speed-lines.

    ``intensity`` ∈ [0, 1] — alpha of the white wash (0.85 punches hard
    without nuking the underlying b-roll completely). ``speedlines``
    controls how busy the radial pattern is; 0 disables them.
    """
    intensity = max(0.0, min(1.0, float(intensity)))
    img = Image.new("RGBA", (width, height), (255, 255, 255, int(255 * intensity)))

    if speedlines <= 0:
        return np.array(img)

    # Speed-lines: thick white strokes radiating from a slightly
    # off-centre focal point, fading toward the canvas edges. The
    # ``seed`` makes the angle pattern reproducible per impact frame.
    rng = random.Random(int(seed))
    cx = width * (0.45 + rng.random() * 0.10)
    cy = height * (0.40 + rng.random() * 0.20)
    diag = math.hypot(width, height)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    for i in range(speedlines):
        angle = (i / speedlines) * 2 * math.pi + rng.random() * 0.12
        # Inner ring keeps the focal point readable.
        r0 = diag * (0.18 + rng.random() * 0.06)
        r1 = diag * (0.55 + rng.random() * 0.15)
        x0 = cx + math.cos(angle) * r0
        y0 = cy + math.sin(angle) * r0
        x1 = cx + math.cos(angle) * r1
        y1 = cy + math.sin(angle) * r1
        thick = max(3, int(diag * (0.005 + rng.random() * 0.004)))
        draw.line([(x0, y0), (x1, y1)], fill=(255, 255, 255, 230), width=thick)

    # Soft blur on the lines so they don't look like CAD strokes.
    overlay = overlay.filter(ImageFilter.GaussianBlur(2))
    img.alpha_composite(overlay)
    return np.array(img)


# --------------- placement ---------------

def find_impact_moments(
    *,
    duration_s: float,
    hook_dur: float = 0.0,
    outro_start: float | None = None,
    scene_starts: Iterable[float] | None = None,
    beat_times: Iterable[float] | None = None,
    max_per_video: int = DEFAULT_MAX_PER_VIDEO,
    min_gap_s: float = DEFAULT_MIN_GAP_S,
    skip_windows: list[tuple[float, float]] | None = None,
    flash_dur_s: float = DEFAULT_FLASH_DUR_S,
) -> list[float]:
    """Pick timestamps where impact frames should fire.

    Preference order (high → low):

      1. End-of-hook boundary (``hook_dur``) — well-documented attention
         spike when the hook resolves and the body starts.
      2. Scene cuts that also fall ON a music beat. We don't flash
         every visual cut; only the audio-aligned ones feel intentional.
      3. ~0.4s before ``outro_start`` so the outro card "lands" with a
         visual snap.

    All candidates are filtered through ``skip_windows`` and the
    ``min_gap_s`` rate limit before being returned.
    """
    if duration_s <= 0:
        return []
    skip = list(skip_windows or [])
    beats = sorted(float(b) for b in (beat_times or []))
    scenes = sorted(float(s) for s in (scene_starts or []))

    # Build candidates with descending priority.
    candidates: list[float] = []
    if hook_dur and hook_dur > 0.3:
        candidates.append(float(hook_dur))
    # Scene boundaries that are within ~0.25s of a music beat get a
    # flash. Tighter than that and beat-sync already snapped them.
    if scenes and beats:
        for sc in scenes:
            if sc <= 1.0 or sc >= duration_s - 1.0:
                continue
            if any(abs(sc - b) < 0.25 for b in beats):
                candidates.append(sc)
    if outro_start is not None and outro_start > 1.0:
        candidates.append(max(0.0, float(outro_start) - 0.4))

    # Deduplicate by 0.1s buckets and order by t.
    seen: set[int] = set()
    ordered: list[float] = []
    for t in candidates:
        key = int(round(t * 10))
        if key in seen:
            continue
        seen.add(key)
        ordered.append(t)
    ordered.sort()

    placed: list[float] = []
    for t in ordered:
        if t < 0 or t >= duration_s - flash_dur_s - 0.05:
            continue
        flash_end = t + flash_dur_s
        if any(flash_end > s and t < e for s, e in skip):
            continue
        if placed and (t - placed[-1]) < min_gap_s:
            continue
        placed.append(t)
        if len(placed) >= max_per_video:
            break
    return placed


# --------------- public API ---------------

def build_overlays(
    *,
    ImageClip,
    width: int,
    height: int,
    duration_s: float,
    hook_dur: float = 0.0,
    outro_start: float | None = None,
    scene_starts: Iterable[float] | None = None,
    beat_times: Iterable[float] | None = None,
    flash_dur_s: float = DEFAULT_FLASH_DUR_S,
    max_per_video: int = DEFAULT_MAX_PER_VIDEO,
    min_gap_s: float = DEFAULT_MIN_GAP_S,
    skip_windows: list[tuple[float, float]] | None = None,
    intensity: float = 0.85,
    speedlines: int = 14,
):
    """Return moviepy ImageClips for each scheduled impact frame.

    No-op (``[]``) when no triggers fit — easy to hide behind a feature
    flag with zero runtime cost.
    """
    if duration_s <= 0:
        return []
    moments = find_impact_moments(
        duration_s=duration_s,
        hook_dur=hook_dur,
        outro_start=outro_start,
        scene_starts=scene_starts,
        beat_times=beat_times,
        max_per_video=max_per_video,
        min_gap_s=min_gap_s,
        skip_windows=skip_windows,
        flash_dur_s=flash_dur_s,
    )
    if not moments:
        return []

    clips = []
    for i, t in enumerate(moments):
        try:
            frame = render_flash_frame(
                width=width, height=height,
                intensity=intensity,
                speedlines=speedlines,
                seed=int(t * 1000) + i,   # stable per-moment variety
            )
            clip = ImageClip(frame).set_start(t).set_duration(flash_dur_s)
            # No crossfade-IN — the punch reads as a hard cut, which is
            # the whole point. We DO fade out so the trailing edge of
            # the flash doesn't clip into the next frame harshly.
            try:
                clip = clip.crossfadeout(min(0.06, flash_dur_s * 0.6))
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"impact_frame: clip build failed at t={t} ({e})")

    if clips:
        logger.info(
            f"impact_frame: placed {len(clips)} flashes at "
            + ", ".join(f"{t:.2f}s" for t in moments[:len(clips)])
        )
    return clips


__all__ = [
    "render_flash_frame",
    "find_impact_moments",
    "build_overlays",
]
