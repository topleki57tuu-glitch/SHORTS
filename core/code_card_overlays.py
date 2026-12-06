"""
Composer integration for code-card overlays.

Loads cards from the sidecar JSON written in the pipeline step, resolves
each card's ``anchor`` phrase to a timestamp via the word-level timing
list, renders the card as a Carbon-style PNG, and emits moviepy
``ImageClip``s positioned at the right spot on the 1080×1920 frame.

Each card now ships with a SCRIM clip — a soft dark rounded rectangle
slightly larger than the card, drawn BEHIND it in z-order. The scrim
locally dims the B-roll under the snippet so the syntax-highlighted
code stays legible against busy backgrounds (the recurring complaint
in the operator's verdict: cards "fight" with stock footage).

Mirrors the signature of every other ``core.*.build_overlays`` helper so
``video_composer`` can plug it in next to ``text_reveal`` /
``keyword_cutaway`` without surprise.
"""
from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from config import settings
from core.code_cards import load_sidecar, resolve_anchor_to_time
from core.code_render import render_code_card
from core.logger import logger


# Position config (px on a 1080×1920 frame). Mid-screen, slightly above
# centre so the karaoke band at the bottom isn't covered.
DEFAULT_TARGET_W = 900            # cap card width regardless of video frame
FADE_IN_S = 0.18
FADE_OUT_S = 0.25
# Scrim geometry: how far the halo extends past the card edges, and the
# pixel radius of the Gaussian blur. Wider+softer reads as "depth";
# tighter+sharper reads as "panel". Tuned to feel like a macOS
# notification background.
SCRIM_PADDING = 70
SCRIM_BLUR = 32
SCRIM_ALPHA = 165  # 0..255 — 165 ≈ 65% opacity, dims B-roll without going opaque
SCRIM_RADIUS = 48


def _pil_to_array(im) -> np.ndarray:
    """Convert a Pillow Image to a numpy array moviepy can consume."""
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    return np.array(im)


def _build_scrim_image(card_size: tuple[int, int]) -> Image.Image:
    """Render a soft dark halo sized to fit ``card_size`` plus padding.

    The output image is intentionally larger than the card so the blur
    fades naturally into the surrounding frame. ``card_size`` is the
    card's PNG dimensions (already includes its own drop-shadow pad);
    we add another ``SCRIM_PADDING`` ring on top of that.
    """
    cw, ch = card_size
    full_w = cw + SCRIM_PADDING * 2
    full_h = ch + SCRIM_PADDING * 2
    img = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (SCRIM_PADDING // 2, SCRIM_PADDING // 2,
         full_w - SCRIM_PADDING // 2, full_h - SCRIM_PADDING // 2),
        radius=SCRIM_RADIUS,
        fill=(0, 0, 0, SCRIM_ALPHA),
    )
    return img.filter(ImageFilter.GaussianBlur(SCRIM_BLUR))


def build_overlays(
    *,
    ImageClip,
    width: int,
    height: int,
    duration_s: float,
    video_id: int,
    words: list[dict] | None,
) -> list:
    """Return ImageClips for code-card overlays. ``[]`` if no cards / no anchors.

    Robust to:
      - missing sidecar (returns [] silently)
      - words list empty (returns [] — without timing we can't anchor)
      - anchor phrase not found in words (skips that card)
      - render failures (logs and skips)

    Each card lasts ``CODE_CARDS_DURATION_S`` seconds with a quick
    crossfade so it doesn't "snap" onto the screen. The card is drawn
    on top of B-roll but BELOW the karaoke layer (caller controls
    z-order via insertion order in ``layers``).
    """
    if not getattr(settings, "CODE_CARDS_ENABLED", False):
        return []
    cards = load_sidecar(video_id)
    if not cards:
        return []
    if not words:
        logger.debug("code_card_overlays: no words available — skipping all cards")
        return []

    dur = float(getattr(settings, "CODE_CARDS_DURATION_S", 4.5))
    target_w = min(int(width * 0.85), DEFAULT_TARGET_W)
    out = []

    for card in cards:
        anchor = card.get("anchor", "")
        rng = resolve_anchor_to_time(anchor, words, default_dur_s=dur)
        if rng is None:
            logger.debug(f"code_card_overlays: no timestamp for anchor {anchor!r}")
            continue
        t0, t1 = rng
        # Clamp end to video duration; a card running past the credits
        # would read as a glitch.
        t1 = min(t1, max(0.0, duration_s - 0.2))
        if t1 - t0 < 0.5:
            continue

        try:
            img = render_code_card(
                card.get("code", ""),
                lang=card.get("lang", "python"),
                width=target_w,
                title=card.get("title"),
            )
        except Exception as e:
            logger.warning(f"code_card_overlays: render failed for {anchor!r}: {e}")
            continue

        try:
            # Card position — centre horizontally, ~30% from top so the
            # 380-px karaoke band at the bottom isn't covered.
            card_x = (width - img.size[0]) // 2
            card_y = int(height * 0.30)
            card_dur = max(0.5, t1 - t0)

            # 1. Scrim: soft dark halo positioned UNDER the card so
            # B-roll behind the snippet darkens locally and the syntax
            # highlight reads even on a chaotic background. We render
            # this once per card (very cheap — single rounded-rect
            # blur) and emit it BEFORE the card clip so moviepy stacks
            # it lower in z-order.
            scrim_img = _build_scrim_image(img.size)
            scrim_arr = _pil_to_array(scrim_img)
            scrim_x = card_x - SCRIM_PADDING
            scrim_y = card_y - SCRIM_PADDING
            scrim_clip = (ImageClip(scrim_arr)
                          .set_start(t0)
                          .set_duration(card_dur)
                          .set_position((scrim_x, scrim_y)))
            try:
                scrim_clip = (scrim_clip
                              .crossfadein(FADE_IN_S)
                              .crossfadeout(FADE_OUT_S))
            except Exception:
                pass
            out.append(scrim_clip)

            # 2. Card on top.
            arr = _pil_to_array(img)
            clip = (ImageClip(arr)
                    .set_start(t0)
                    .set_duration(card_dur)
                    .set_position((card_x, card_y)))
            try:
                clip = clip.crossfadein(FADE_IN_S).crossfadeout(FADE_OUT_S)
            except Exception:
                # Older moviepy: fade methods may not exist on ImageClip;
                # the abrupt cut is acceptable.
                pass
            out.append(clip)
        except Exception as e:
            logger.warning(f"code_card_overlays: clip build failed for {anchor!r}: {e}")
            continue

    if out:
        # Each card emits a (scrim, card) pair, so divide for the human
        # log line. Floor-divide guards against any future single-clip
        # variant we might add.
        n_cards = len(out) // 2 if len(out) % 2 == 0 else (len(out) + 1) // 2
        logger.info(f"code_card_overlays: placed {n_cards} cards (with scrim)")
    return out
