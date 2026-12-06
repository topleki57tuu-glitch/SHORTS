"""
Channel watermark + brand stamp.

Two attribution layers added to every video:
  1. Persistent corner watermark — small `@CHANNEL_HANDLE` (and optional
     logo from `assets/brand/logo.png`) at low opacity, present every
     frame. Survives short-form repost/screen-grab.
  2. Outro brand stamp — 1.5s end-card with full-size logo + handle.
     Built as a moviepy clip the composer concatenates after the main
     video (or overlays last second).

Module exposes pure-numpy frame builders so it can be unit-tested
without moviepy. The composer wraps each frame in `ImageClip` and
positions / sets duration / opacity.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent


# --------------- helpers ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _logo_path() -> Path | None:
    raw = (getattr(settings, "BRAND_LOGO_PATH", "") or "").strip()
    if not raw:
        # Default location.
        guess = _ROOT / "assets" / "brand" / "logo.png"
        return guess if guess.exists() else None
    p = Path(raw)
    if not p.is_absolute():
        p = _ROOT / p
    return p if p.exists() else None


def _channel_handle() -> str:
    """Normalised handle starting with `@`."""
    h = (getattr(settings, "CHANNEL_HANDLE", "") or "").strip()
    if not h:
        return ""
    if not h.startswith("@"):
        h = "@" + h
    return h


# --------------- corner watermark ---------------

def build_watermark_overlay(
    *, width: int, height: int, opacity: float = 0.35,
    position: str = "top_right",
) -> np.ndarray | None:
    """RGBA frame for the persistent watermark overlay.

    Returns None when neither logo nor handle is configured.
    """
    handle = _channel_handle()
    logo = _logo_path()
    if not handle and not logo:
        return None

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Geometry: pin to one of four corners with a 32px margin.
    margin = 32
    text_size = max(28, height // 38)
    font = _load_font(text_size)
    bbox = draw.textbbox((0, 0), handle or "logo", font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    logo_img: Image.Image | None = None
    logo_w = logo_h = 0
    if logo is not None:
        try:
            logo_img = Image.open(logo).convert("RGBA")
            target_h = max(36, height // 30)
            ratio = target_h / max(1, logo_img.height)
            logo_w = int(logo_img.width * ratio)
            logo_h = int(logo_img.height * ratio)
            logo_img = logo_img.resize((logo_w, logo_h), Image.LANCZOS)
        except Exception as e:
            logger.debug(f"watermark: logo load failed ({e})")
            logo_img = None

    block_w = max(text_w, logo_w)
    block_h = (logo_h + 8 if logo_img else 0) + (text_h if handle else 0)

    if position == "top_right":
        ax = width - margin - block_w
        ay = margin
    elif position == "top_left":
        ax = margin
        ay = margin
    elif position == "bottom_right":
        ax = width - margin - block_w
        ay = height - margin - block_h
    else:  # bottom_left
        ax = margin
        ay = height - margin - block_h

    cur_y = ay
    if logo_img is not None:
        img.paste(logo_img, (ax + (block_w - logo_w) // 2, cur_y), logo_img)
        cur_y += logo_h + 8
    if handle:
        # Soft black stroke for legibility on bright backgrounds.
        for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
            draw.text(
                (ax + (block_w - text_w) // 2 + dx, cur_y + dy),
                handle, font=font, fill=(0, 0, 0, 200),
            )
        draw.text(
            (ax + (block_w - text_w) // 2, cur_y),
            handle, font=font, fill=(255, 255, 255, 255),
        )

    if 0.0 < opacity < 1.0:
        # Scale the alpha channel uniformly.
        alpha = img.split()[-1]
        alpha = alpha.point(lambda a: int(a * opacity))
        img.putalpha(alpha)
    return np.array(img)


# --------------- outro brand stamp ---------------

def _vertical_gradient(
    width: int, height: int,
    top: tuple[int, int, int],
    bottom: tuple[int, int, int],
) -> Image.Image:
    """Linear vertical gradient. ``top`` at y=0, ``bottom`` at y=height-1."""
    img = Image.new("RGB", (width, height), top)
    arr = np.array(img, dtype=np.float32)
    ts = np.linspace(0.0, 1.0, height, dtype=np.float32).reshape(-1, 1)
    top_a = np.array(top, dtype=np.float32)
    bot_a = np.array(bottom, dtype=np.float32)
    rows = top_a * (1.0 - ts) + bot_a * ts  # (H, 3)
    arr[:, :, :] = rows[:, np.newaxis, :]
    return Image.fromarray(arr.astype(np.uint8), "RGB")


def build_brand_stamp(*, width: int, height: int) -> np.ndarray | None:
    """Full-bleed 1.5s end-card.

    Designed to read as a deliberate brand finale even when no logo is
    configured — gradient backdrop, big handle wordmark with a soft glow,
    two horizontal accent bars, optional tagline, and a subscribe-prompt
    chevron near the bottom. Returns ``None`` only when both handle and
    logo are missing (caller skips the layer).

    Visual anatomy (y is relative to height):
      0.00–0.06  top gradient strip
      0.10       top accent bar (cyan→magenta)
      0.18–0.42  logo (when available) OR pre-handle spacer
      0.46–0.58  HANDLE — big sans-serif, white with subtle drop-glow
      0.62–0.68  tagline (when set)
      0.78       bottom accent bar
      0.84–0.92  subscribe CTA: "⌃ ПОДПИШИСЬ"
    """
    handle = _channel_handle()
    logo = _logo_path()
    if not handle and logo is None:
        return None

    # Backdrop: deep indigo → near-black so the wordmark pops. Matches the
    # purple-tinted palette used elsewhere (neon_purple grader, mid-roll
    # subscribe overlay) so the finale feels on-brand rather than alien.
    bg = _vertical_gradient(
        width, height,
        top=(22, 14, 44),     # indigo
        bottom=(6, 6, 14),    # near-black
    )
    img = bg.convert("RGBA")
    draw = ImageDraw.Draw(img)

    # --- accent bars (cyan→magenta gradient) ---
    def _accent_bar(y: int, h: int) -> None:
        bar = Image.new("RGB", (width, max(1, h)), (0, 0, 0))
        bar_arr = np.array(bar, dtype=np.float32)
        xs = np.linspace(0.0, 1.0, width, dtype=np.float32).reshape(1, -1)
        cyan = np.array((34, 211, 238), dtype=np.float32)
        magenta = np.array((236, 72, 153), dtype=np.float32)
        cols = cyan * (1.0 - xs[..., np.newaxis]) + magenta * xs[..., np.newaxis]
        bar_arr[:, :, :] = cols  # (1, W, 3) broadcasts to (h, W, 3)
        bar_img = Image.fromarray(bar_arr.astype(np.uint8), "RGB").convert("RGBA")
        img.paste(bar_img, (0, y), bar_img)

    _accent_bar(int(height * 0.10), max(3, height // 540))
    _accent_bar(int(height * 0.78), max(3, height // 540))

    # --- logo (optional) ---
    logo_bottom_y = int(height * 0.42)
    if logo is not None:
        try:
            logo_img = Image.open(logo).convert("RGBA")
            target_h = int(height * 0.22)
            ratio = target_h / max(1, logo_img.height)
            lw = int(logo_img.width * ratio)
            lh = int(logo_img.height * ratio)
            logo_img = logo_img.resize((lw, lh), Image.LANCZOS)
            ly = int(height * 0.20)
            img.paste(logo_img, ((width - lw) // 2, ly), logo_img)
            logo_bottom_y = ly + lh
        except Exception as e:
            logger.debug(f"brand_stamp: logo load failed ({e})")

    # --- big handle wordmark ---
    if handle:
        # Scale handle to fit ~70% of width even on long handles.
        max_w = int(width * 0.78)
        size = max(72, height // 11)
        font = _load_font(size)
        bbox = draw.textbbox((0, 0), handle, font=font)
        while (bbox[2] - bbox[0]) > max_w and size > 36:
            size -= 6
            font = _load_font(size)
            bbox = draw.textbbox((0, 0), handle, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        # Centre the wordmark in the visual sweet spot (slightly below
        # geometric centre so the eye reads it after the logo region).
        hx = (width - tw) // 2
        hy = max(logo_bottom_y + int(height * 0.04), int(height * 0.46))

        # Soft outer glow — translucent magenta to lock the brand colour
        # and lift the text off the dark gradient even on small screens.
        glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
        glow_draw = ImageDraw.Draw(glow)
        for radius, alpha in ((8, 60), (4, 100)):
            for dx in range(-radius, radius + 1, max(1, radius // 2)):
                for dy in range(-radius, radius + 1, max(1, radius // 2)):
                    glow_draw.text(
                        (hx + dx, hy + dy), handle, font=font,
                        fill=(236, 72, 153, alpha),
                    )
        img = Image.alpha_composite(img, glow)
        draw = ImageDraw.Draw(img)
        # White wordmark on top of glow.
        draw.text((hx, hy), handle, font=font, fill=(255, 255, 255, 255))

        # Tagline beneath the wordmark.
        tagline = (getattr(settings, "BRAND_TAGLINE", "") or "").strip()
        cy = hy + th + max(20, height // 60)
        if tagline:
            tfont = _load_font(max(32, height // 30))
            tbbox = draw.textbbox((0, 0), tagline, font=tfont)
            tx = (width - (tbbox[2] - tbbox[0])) // 2
            draw.text((tx, cy), tagline, font=tfont, fill=(200, 200, 220, 255))

    # --- subscribe CTA ---
    # Localised label. The chevron is drawn as a PIL polygon (not a glyph)
    # so we don't depend on Unicode arrow support in Arial Bold — earlier
    # attempts with "⌃" rendered as tofu boxes on the production fonts.
    lang = (getattr(settings, "LANG", "") or "ru").lower()
    cta = "ПОДПИШИСЬ" if lang.startswith("ru") else "SUBSCRIBE"
    cta_size = max(34, height // 28)
    cta_font = _load_font(cta_size)
    cbbox = draw.textbbox((0, 0), cta, font=cta_font)
    cw = cbbox[2] - cbbox[0]
    ch = cbbox[3] - cbbox[1]
    # Chevron geometry — equilateral, pointing up, sized to the CTA cap height.
    chev_h = int(ch * 0.85)
    chev_w = chev_h
    gap = max(12, cta_size // 3)
    total_w = chev_w + gap + cw
    cx = (width - total_w) // 2
    cy_cta = int(height * 0.86) - ch // 2
    # Chevron centred vertically against the text baseline.
    chev_y_top = cy_cta + (ch - chev_h) // 2
    pts = [
        (cx, chev_y_top + chev_h),                     # bottom-left
        (cx + chev_w // 2, chev_y_top),                # apex
        (cx + chev_w, chev_y_top + chev_h),            # bottom-right
        (cx + chev_w - max(3, chev_w // 8),
         chev_y_top + chev_h),                          # bottom-right inner
        (cx + chev_w // 2,
         chev_y_top + max(3, chev_h // 6)),            # apex inner
        (cx + max(3, chev_w // 8),
         chev_y_top + chev_h),                          # bottom-left inner
    ]
    # Drop shadow first, then fill.
    shadow_pts = [(x + 3, y + 3) for x, y in pts]
    draw.polygon(shadow_pts, fill=(0, 0, 0, 220))
    draw.polygon(pts, fill=(255, 232, 0, 255))
    # CTA text with black stroke for legibility.
    tx = cx + chev_w + gap
    for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, 2)):
        draw.text((tx + dx, cy_cta + dy), cta, font=cta_font, fill=(0, 0, 0, 220))
    draw.text((tx, cy_cta), cta, font=cta_font, fill=(255, 232, 0, 255))

    return np.array(img.convert("RGB"))
