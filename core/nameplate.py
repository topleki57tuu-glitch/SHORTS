"""
Lower-third name plate.

Slides a wide horizontal bar across the screen — sitting JUST ABOVE the
karaoke caption pill — when a known "named entity" is mentioned (a
person, library, tool, company). Stays for ~1.8s so the eye has time
to read it. Documentary / news-package style.

Reuses the manifest from ``core.image_cutaway`` so the same vocabulary
fires both layers, but with different visual treatment:

  - ``image_cutaway`` → small badge on the right edge, ~0.7s.
  - ``nameplate``     → wide lower-third bar, ~1.8s, AT MOST ONCE per video.

Coordination: ``nameplate`` runs FIRST, picks one trigger, and reports
its icon back so ``image_cutaway`` can exclude it. The same brand never
shows up as both a right-edge cutaway and a lower-third bar at the same
moment.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.image_cutaway import (
    Trigger,
    find_cutaway_moments,
    load_manifest,
    resolve_icon_image,
)
from core.logger import logger


DEFAULT_HOLD_DUR_S = 1.6
DEFAULT_FADE_IN_S = 0.20
DEFAULT_FADE_OUT_S = 0.25


# Geometry, expressed as fractions of the canvas so the layout scales
# cleanly across any input resolution. The plate sits in the band that
# is empty in our standard layout: above the karaoke captions
# (~bottom-third) and below the active centre region.
_BAR_W_FRAC = 0.88
_BAR_H_FRAC = 0.115
_BAR_Y_FRAC = 0.62        # top of the bar, normalised to canvas height
_ICON_FRAC = 0.78         # icon takes ~78% of the bar height


# --------------- font ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


# --------------- selection ---------------

def select_nameplate(
    words: list[dict] | None,
    *,
    duration_s: float,
    skip_windows: list[tuple[float, float]] | None = None,
    plate_dur_s: float = DEFAULT_HOLD_DUR_S
    + DEFAULT_FADE_IN_S
    + DEFAULT_FADE_OUT_S,
    manifest_path: str | Path | None = None,
) -> tuple[float, Trigger] | None:
    """Pick the single best moment for a nameplate, or ``None``.

    "Best" = first eligible match. We don't try to score brands by
    importance; the script's natural ordering already tells us what's
    introduced first, and the lower-third format reads as introducing
    a subject — placing it on a later mention feels off.
    """
    if not words or duration_s <= 0:
        return None
    mpath = Path(manifest_path) if manifest_path else _default_manifest_path()
    manifest = load_manifest(mpath)
    if not manifest:
        return None
    placements = find_cutaway_moments(
        words, manifest,
        duration_s=duration_s,
        skip_windows=skip_windows,
        max_per_video=1,
        min_gap_s=0.0,
        cutaway_dur_s=plate_dur_s,
    )
    if not placements:
        return None
    return placements[0]


# --------------- rendering ---------------

def render_nameplate_frame(
    trigger: Trigger,
    *,
    width: int,
    height: int,
    icon_img: Image.Image,
    sub_label: str | None = None,
) -> np.ndarray:
    """Full-screen RGBA frame with the lower-third bar painted.

    Layout: dark glassy bar across ~88% of the canvas, anchored above
    the karaoke band. Yellow accent stripe on the left edge, icon next
    to it, then big white name. Optional small grey ``sub_label`` line
    underneath (e.g. "Python language" / "AI startup").
    """
    bar_w = int(width * _BAR_W_FRAC)
    bar_h = int(height * _BAR_H_FRAC)
    bx = (width - bar_w) // 2
    by = int(height * _BAR_Y_FRAC)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Drop shadow.
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    try:
        sdraw.rounded_rectangle(
            [bx + 4, by + 8, bx + bar_w + 4, by + bar_h + 8],
            radius=24, fill=(0, 0, 0, 160),
        )
    except AttributeError:
        sdraw.rectangle(
            [bx + 4, by + 8, bx + bar_w + 4, by + bar_h + 8], fill=(0, 0, 0, 160),
        )
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))

    draw = ImageDraw.Draw(canvas)

    # Bar.
    try:
        draw.rounded_rectangle(
            [bx, by, bx + bar_w, by + bar_h], radius=24,
            fill=(15, 17, 32, 235),
            outline=(255, 255, 255, 200), width=3,
        )
    except AttributeError:
        draw.rectangle([bx, by, bx + bar_w, by + bar_h], fill=(15, 17, 32, 235))

    # Yellow accent stripe on the LEFT edge — signature element.
    stripe_w = max(8, bar_h // 9)
    try:
        draw.rounded_rectangle(
            [bx + 12, by + 12, bx + 12 + stripe_w, by + bar_h - 12],
            radius=stripe_w // 2, fill=(255, 232, 0, 255),
        )
    except AttributeError:
        draw.rectangle(
            [bx + 12, by + 12, bx + 12 + stripe_w, by + bar_h - 12],
            fill=(255, 232, 0, 255),
        )

    # Icon — square, scaled to bar height.
    icon_target = int(bar_h * _ICON_FRAC)
    if icon_img.size != (icon_target, icon_target):
        icon_img = icon_img.copy()
        icon_img.thumbnail((icon_target, icon_target), Image.Resampling.LANCZOS)
    iw, ih = icon_img.size
    ix = bx + 12 + stripe_w + 24
    iy = by + (bar_h - ih) // 2
    canvas.alpha_composite(icon_img, (ix, iy))

    # Name.
    name_text = (trigger.label or trigger.icon).upper()[:24]
    name_size = max(40, int(bar_h * 0.42))
    name_font = _load_font(name_size)
    nb = draw.textbbox((0, 0), name_text, font=name_font)
    nh = nb[3] - nb[1]
    text_x = ix + iw + 32
    if sub_label:
        # Two-line layout — name slightly above centre.
        text_y = by + int(bar_h * 0.18) - nb[1]
    else:
        text_y = by + (bar_h - nh) // 2 - nb[1]
    for dx in (-2, 0, 2):
        for dy in (-2, 0, 2):
            if dx or dy:
                draw.text((text_x + dx, text_y + dy), name_text,
                          font=name_font, fill=(0, 0, 0, 220))
    draw.text((text_x, text_y), name_text, font=name_font, fill=(255, 255, 255, 255))

    if sub_label:
        sub_text = sub_label.upper()[:36]
        sub_size = max(22, int(bar_h * 0.20))
        sub_font = _load_font(sub_size)
        sb = draw.textbbox((0, 0), sub_text, font=sub_font)
        sub_y = by + int(bar_h * 0.62) - sb[1]
        draw.text(
            (text_x + 2, sub_y + 2), sub_text,
            font=sub_font, fill=(0, 0, 0, 220),
        )
        draw.text(
            (text_x, sub_y), sub_text,
            font=sub_font, fill=(200, 200, 210, 255),
        )

    return np.array(canvas)


# --------------- defaults / helpers ---------------

def _default_manifest_path() -> Path:
    from config import settings
    return settings.PROJECT_ROOT / "assets" / "icons" / "_manifest.yaml"


def _default_icons_dir() -> Path:
    from config import settings
    return settings.PROJECT_ROOT / "assets" / "icons"


# --------------- public API ---------------

def build_overlays(
    *,
    ImageClip,
    words: list[dict] | None,
    width: int,
    height: int,
    duration_s: float,
    hold_dur_s: float = DEFAULT_HOLD_DUR_S,
    fade_in_s: float = DEFAULT_FADE_IN_S,
    fade_out_s: float = DEFAULT_FADE_OUT_S,
    skip_windows: list[tuple[float, float]] | None = None,
    manifest_path: str | Path | None = None,
    icons_dir: str | Path | None = None,
):
    """Return ``(clips, exclude_icon_set)``.

    ``clips``               — list of moviepy clips (0 or 1).
    ``exclude_icon_set``    — set of icon names that downstream layers
                              should treat as "already used" so the
                              same brand doesn't fire as a small
                              cutaway right after the lower-third.
    """
    total = hold_dur_s + fade_in_s + fade_out_s
    pick = select_nameplate(
        words, duration_s=duration_s,
        skip_windows=skip_windows,
        plate_dur_s=total,
        manifest_path=manifest_path,
    )
    if pick is None:
        return [], set()
    t, trig = pick
    idir = Path(icons_dir) if icons_dir else _default_icons_dir()
    try:
        icon = resolve_icon_image(trig, icons_dir=idir)
        frame = render_nameplate_frame(
            trig, width=width, height=height, icon_img=icon,
        )
        clip = (
            ImageClip(frame)
            .set_start(t)
            .set_duration(total)
        )
        try:
            clip = clip.crossfadein(fade_in_s).crossfadeout(fade_out_s)
        except Exception:
            pass
        logger.info(
            f"nameplate: '{trig.label}' at t={t:.2f}s ({total:.2f}s)"
        )
        return [clip], {trig.icon}
    except Exception as e:
        logger.warning(f"nameplate: build failed ({e})")
        return [], set()


__all__ = [
    "select_nameplate",
    "render_nameplate_frame",
    "build_overlays",
]
