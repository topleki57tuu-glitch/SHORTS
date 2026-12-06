"""
Neon Border Glow & Breathing Vignette.

Renders a thin, glowing neon border around the entire 9:16 frame that
slowly pulses ("breathes") at ~1.5 Hz. The effect:

  1. Creates a premium, cinematic feel ("frame effect").
  2. Subtly draws the viewer's eye toward the centre of the screen.
  3. Discourages swiping — the illuminated edges make the frame feel
     intentional and anchored.

Implementation details:
  - PIL-based: draws a rounded-rectangle outline on a transparent
    canvas, applies a Gaussian blur for the glow, then composites the
    sharp outline on top.
  - Breathing formula: ``alpha(t) = base + amp * sin(2π · freq · t)``.
  - Colour follows the project accent (default: electric cyan).
  - Delivered as a moviepy ``VideoClip`` with ``make_frame``.
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from config import settings
from core.logger import logger


# ─── Tunables ────────────────────────────────────────────────────────────────

# Tunables tuned May 2026 after a smoke render showed the original 6 px
# stroke + 18 px blur was being annihilated by NVENC at cq=23 — the glow
# was mathematically present (mean delta ~1.5 over a (20,20,20) base) but
# visually invisible on a real 1080×1920 frame after compression. Doubled
# the stroke and bumped the blur radius / floor opacity so the rim is
# always at least faintly glowing, even at the breathing trough.
BORDER_THICKNESS    = 12       # px — the sharp inner stroke (was 6)
GLOW_BLUR_RADIUS    = 28       # px — Gaussian blur for the outer glow (was 18)
GLOW_SPREAD         = 22       # px — how far the glow extends beyond the border (was 14)
CORNER_RADIUS       = 28       # rounded corners of the border
BREATHE_FREQ_HZ     = 1.2      # pulsation frequency (slightly slower → calmer)
BREATHE_ALPHA_BASE  = 0.65     # minimum opacity (was 0.45) — never invisible
BREATHE_ALPHA_AMP   = 0.30     # amplitude of the pulse (was 0.45) — gentler swing

# Default neon colour: electric cyan  (R, G, B).
DEFAULT_GLOW_RGB    = (0, 220, 255)


# ─── Core renderer ───────────────────────────────────────────────────────────

def _render_border(
    width: int,
    height: int,
    alpha_01: float,
    *,
    color_rgb: tuple[int, int, int] = DEFAULT_GLOW_RGB,
) -> np.ndarray:
    """Return an RGBA numpy array of a glowing border at the given opacity."""
    alpha = int(max(0, min(255, alpha_01 * 255)))
    glow_alpha = int(alpha * 0.6)

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # ── Glow layer (blurred, thicker stroke) ─────────────────────────────
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    inset = GLOW_SPREAD
    r, g, b = color_rgb
    try:
        gd.rounded_rectangle(
            [inset, inset, width - inset, height - inset],
            radius=CORNER_RADIUS + 8,
            outline=(r, g, b, glow_alpha),
            width=BORDER_THICKNESS + GLOW_SPREAD,
        )
    except AttributeError:
        # Fallback for older Pillow without rounded_rectangle.
        gd.rectangle(
            [inset, inset, width - inset, height - inset],
            outline=(r, g, b, glow_alpha),
            width=BORDER_THICKNESS + GLOW_SPREAD,
        )
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(GLOW_BLUR_RADIUS)))

    # ── Sharp border on top ──────────────────────────────────────────────
    draw = ImageDraw.Draw(img)
    pad = BORDER_THICKNESS // 2 + 2
    try:
        draw.rounded_rectangle(
            [pad, pad, width - pad, height - pad],
            radius=CORNER_RADIUS,
            outline=(r, g, b, alpha),
            width=BORDER_THICKNESS,
        )
    except AttributeError:
        draw.rectangle(
            [pad, pad, width - pad, height - pad],
            outline=(r, g, b, alpha),
            width=BORDER_THICKNESS,
        )

    return np.array(img)


# ─── Public API ──────────────────────────────────────────────────────────────

def generate_glow_clip(
    duration: float,
    *,
    width: int = 1080,
    height: int = 1920,
    fps: int = 24,
    color_rgb: tuple[int, int, int] = DEFAULT_GLOW_RGB,
):
    """Create a transparent VideoClip with the pulsating neon border.

    Returns ``None`` if the feature is disabled in config.
    """
    # Gate is owned by ``video_composer`` via ``overlay_bandits.pick``.
    # We keep the helper renderable on direct invocation (smoke tests,
    # ad-hoc previews) and trust callers to honour the bandit decision.

    logger.info("vignette_glow: generating breathing neon border overlay …")

    try:
        from moviepy.editor import VideoClip

        # moviepy's CompositeVideoClip blits each layer onto the base via
        # ``blit_on`` which insists on RGB (H, W, 3) frames; an RGBA frame
        # explodes with "could not broadcast (H, W, 4) into (H, W, 3)". The
        # canonical pattern is to split RGBA into:
        #   - an RGB ``VideoClip`` carrying just the colour channels, and
        #   - a single-channel mask ``VideoClip`` (``ismask=True``) that
        #     supplies the alpha as 0..1 floats.
        # ``set_mask`` then wires them together so the composite respects
        # transparency.
        #
        # Single-frame cache: moviepy's iter_frames driver pulls the RGB
        # frame and then immediately the mask for the SAME ``t`` from the
        # paired clips. Without the cache we'd re-run the full PIL render
        # twice per output frame — a regression that pushed 36s video
        # encode from 7s to 1391s in May 2026. We only need a 1-slot cache
        # because moviepy never goes back to a previous ``t``.
        import functools

        @functools.lru_cache(maxsize=32)
        def _rgba_for(t: float) -> np.ndarray:
            phase = math.sin(2 * math.pi * BREATHE_FREQ_HZ * t)
            alpha_01 = BREATHE_ALPHA_BASE + BREATHE_ALPHA_AMP * phase
            return _render_border(width, height, alpha_01, color_rgb=color_rgb)

        def make_frame_rgb(t):
            return _rgba_for(t)[:, :, :3]

        def make_frame_mask(t):
            # Alpha channel as float in [0, 1] — the format moviepy masks
            # require. ``ismask=True`` tells moviepy to treat single-channel
            # output as a transparency mask rather than a greyscale frame.
            return _rgba_for(t)[:, :, 3].astype("float32") / 255.0

        mask_clip = VideoClip(make_frame_mask, ismask=True, duration=duration)
        clip = (
            VideoClip(make_frame_rgb, duration=duration)
            .set_fps(fps)
            .set_mask(mask_clip)
        )
        logger.info(
            f"vignette_glow: {duration:.1f}s clip @ {fps} fps, "
            f"breathe {BREATHE_FREQ_HZ} Hz, colour {color_rgb}"
        )
        return clip

    except Exception as e:
        logger.error(f"vignette_glow: clip build failed ({e})")
        return None


__all__ = [
    "generate_glow_clip",
]
