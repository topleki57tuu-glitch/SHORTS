"""
Subtle merch / product overlay (FC).

Renders a tiny corner badge with the product/merch name + arrow in the
last 2.5–3 seconds of the video. Designed NOT to compete with `replay_bait`
or `next_video_teaser` overlays — it sits in the opposite corner and
appears 200ms BEFORE the teaser, then fades.

Only activated when `MERCH_OVERLAY_ENABLED` is on AND `MERCH_PRODUCT_NAME`
is non-empty. Conservative defaults: 14% opacity background pill,
~120px wide, bottom-left corner.

Renders via PIL → numpy → moviepy ImageClip, same pattern as
`watermark.py` / `pattern_interrupt.py`.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config import settings
from core.logger import logger


DEFAULT_DURATION_S = 2.5
DEFAULT_TAIL_OFFSET_S = 0.2   # how many seconds before the very end to start
PADDING_PX = 18


def _load_font(size: int):
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_pill(label: str, *, width: int, height: int) -> np.ndarray:
    """Render a pill-shaped badge with rounded corners."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Pill background (soft dark with brand accent border).
    radius = height // 2
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=radius,
        fill=(15, 15, 20, 220),
        outline=(255, 215, 0, 255),
        width=2,
    )
    font = _load_font(max(14, height - 16))
    # Arrow + text.
    text = f"🛒 {label}  ⇧"
    try:
        tw = draw.textlength(text, font=font)
    except AttributeError:
        tw = font.getsize(text)[0]
    tx = max(0, (width - int(tw)) // 2)
    ty = (height - font.size if hasattr(font, "size") else (height - 18)) // 2
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))
    return np.array(img)


def build_overlay(
    *, ImageClip: Any, video_w: int, video_h: int, duration_s: float,
    label: str | None = None,
):
    """Return a moviepy ImageClip pinned to the bottom-left of the last
    ~2.5s of the video, or `None` when feature is disabled / misconfigured.
    """
    if not getattr(settings, "MERCH_OVERLAY_ENABLED", False):
        return None
    label = (label or getattr(settings, "MERCH_PRODUCT_NAME", "") or "").strip()
    if not label:
        return None
    if duration_s < 5.0:
        return None
    pill_h = max(34, video_h // 24)
    # Width roughly proportional to label length, clamped.
    pill_w = min(video_w - 2 * PADDING_PX, max(180, int(len(label) * pill_h * 0.55) + 80))
    frame = _draw_pill(label, width=pill_w, height=pill_h)
    try:
        clip = ImageClip(frame, ismask=False, transparent=True)
    except TypeError:
        clip = ImageClip(frame)
    # Last 2.5s, fade-in 200ms, fade-out 300ms.
    start = max(0.0, duration_s - DEFAULT_DURATION_S - DEFAULT_TAIL_OFFSET_S)
    end = max(start + 0.5, duration_s - DEFAULT_TAIL_OFFSET_S)
    clip = clip.set_start(start).set_duration(end - start)
    try:
        clip = clip.set_position((PADDING_PX, video_h - pill_h - PADDING_PX))
    except Exception:
        pass
    try:
        clip = clip.crossfadein(0.2).crossfadeout(0.3)
    except Exception:
        pass
    logger.info(
        f"merch_overlay: built {pill_w}x{pill_h} pill for {label!r} "
        f"at t={start:.2f}-{end:.2f}"
    )
    return clip


__all__ = ["build_overlay"]
