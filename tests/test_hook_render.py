"""Tests for the main-video hook overlay (``_render_hook``).

Regression motivation: the audit at video_67 showed the yellow hook
text fighting bright B-roll content (lab equipment / sky glare) and
losing — even with a 5×5 stroke grid the eye couldn't catch the words
in the critical first 1.5s. The redesign drops a semi-opaque dark
``card`` underneath the text so contrast is guaranteed regardless of
B-roll.

These tests pin the visual contract:
  - card backdrop is rendered (alpha ≈ 178 in a band around the text)
  - yellow text reads on top of the card
  - empty / very short hooks degrade gracefully
"""

import numpy as np
import pytest

from core.video_composer import VideoComposer


def _vc():
    """Construct a VideoComposer without touching its __init__ side-effects.

    ``__init__`` boots database connections and reads filesystem paths
    that aren't relevant for pure-frame tests, so we instantiate via
    ``__new__`` and stamp on just the dimensions the renderer needs.
    """
    vc = VideoComposer.__new__(VideoComposer)
    vc.WIDTH = 1080
    vc.HEIGHT = 1920
    vc.HOOK_FONT_SIZE = 110
    # ``_wrap_lines`` is a method on the class — bind it explicitly.
    vc._wrap_lines = VideoComposer._wrap_lines.__get__(vc)
    return vc


def test_hook_renders_correct_canvas_shape():
    frame = _vc()._render_hook("Краткий заголовок")
    assert frame.shape == (1920, 1080, 4), "must match HEIGHT × WIDTH × RGBA"
    assert frame.dtype == np.uint8


def test_hook_paints_yellow_text_on_dark_card():
    """Centre of frame should land inside the dark-card region (alpha
    ≈ 178) OR on yellow text (R≈255, G≈235, B≈0). Either way, NOT
    transparent — the redesign guarantees a readable surface around
    the centred hook."""
    frame = _vc()._render_hook("Облачные LLM или локальные?")
    cy, cx = 1920 // 2 - 100, 1080 // 2  # hook is offset slightly above middle
    pixel = frame[cy, cx]
    assert int(pixel[3]) > 0, "centre pixel must not be transparent"


def test_hook_card_backdrop_present():
    """The redesign adds a 70% opaque black card. We detect it by
    sampling pixels near the centre and checking that a substantial
    band has the card's alpha (178). Pre-redesign frames were
    uniformly transparent except for the text strokes themselves."""
    frame = _vc()._render_hook("Заголовок про облачные модели и латентность")
    alpha = frame[..., 3]
    # Count pixels that look like the card backdrop (alpha around 178).
    card_pixels = int(((alpha >= 170) & (alpha <= 200)).sum())
    # Card padding × text width should produce thousands of such pixels;
    # without the card this band is zero.
    assert card_pixels > 5000, (
        f"expected the dark card to cover thousands of pixels, "
        f"got {card_pixels} — backdrop redesign regressed"
    )


def test_hook_yellow_text_visible_above_card():
    """RGB ≈ (255, 235, 0) text pixels must exist on top of the card.
    Without the redesign they'd still exist; with it they MUST stay
    visible (i.e. card alpha doesn't accidentally cover them)."""
    frame = _vc()._render_hook("Тестовый заголовок")
    r, g, b = frame[..., 0], frame[..., 1], frame[..., 2]
    yellow_mask = (r > 240) & (g > 220) & (b < 40) & (frame[..., 3] > 200)
    yellow_pixels = int(yellow_mask.sum())
    assert yellow_pixels > 1000, (
        f"yellow hook text barely visible ({yellow_pixels} px) — "
        "card may be obscuring it"
    )


def test_hook_empty_text_degrades_gracefully():
    """Empty / whitespace-only hook string must not crash. Output is
    fully transparent (no card to paint when there's no text)."""
    frame = _vc()._render_hook("")
    assert frame.shape == (1920, 1080, 4)
    # No card and no text → frame should be mostly transparent.
    assert int(frame[..., 3].max()) == 0


def test_hook_short_text_still_gets_card():
    """Even single-word hooks deserve the readability backdrop —
    don't gate the card on text length."""
    frame = _vc()._render_hook("Внимание!")
    alpha = frame[..., 3]
    card_pixels = int(((alpha >= 170) & (alpha <= 200)).sum())
    assert card_pixels > 1000, "short-text hook missing card backdrop"


def test_hook_long_text_wraps_and_card_grows():
    """Long hooks span multiple lines — the card must grow to cover
    them all rather than clipping at a fixed height."""
    long_hook = (
        "Это очень длинный заголовок который должен переноситься "
        "на несколько строк чтобы проверить рост card backdrop"
    )
    frame = _vc()._render_hook(long_hook)
    alpha = frame[..., 3]
    # Find the vertical extent of card pixels.
    card_rows = np.where(((alpha >= 170) & (alpha <= 200)).any(axis=1))[0]
    assert card_rows.size >= 1
    card_height = int(card_rows.max() - card_rows.min())
    # Multi-line hook → card height should be > one line of text
    # (HOOK_FONT_SIZE=110 → single line ≈ 130px; multi-line ≥ 260px).
    assert card_height > 200, (
        f"card height {card_height}px suggests it's not wrapping "
        "with the text"
    )
