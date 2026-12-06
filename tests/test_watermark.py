"""Unit tests for core.watermark."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import watermark as wm  # noqa: E402


def test_no_watermark_when_no_handle_no_logo(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "")
    monkeypatch.setattr(settings, "BRAND_LOGO_PATH", "/no/such/file.png")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_watermark_overlay(width=200, height=400)
    assert out is None


def test_watermark_with_handle_only(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "@aidev")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_watermark_overlay(width=200, height=400, opacity=0.5)
    assert out is not None
    assert isinstance(out, np.ndarray)
    assert out.shape[:2] == (400, 200)
    assert out.shape[2] == 4  # RGBA
    # Must have SOME non-transparent pixel.
    assert int(out[..., 3].max()) > 0
    # Opacity scaled — max alpha shouldn't be 255 anymore.
    assert int(out[..., 3].max()) <= 200


def test_watermark_handle_normalisation(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "aidev")  # no @ prefix
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_watermark_overlay(width=300, height=600)
    assert out is not None  # _channel_handle prepends '@'


def test_brand_stamp_skips_when_no_brand(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_brand_stamp(width=200, height=400)
    assert out is None


def test_brand_stamp_renders_handle(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "@aidev")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_brand_stamp(width=400, height=800)
    assert out is not None
    assert out.shape[:2] == (800, 400)
    # Must be RGB (3 channels) with non-trivial content.
    assert out.shape[2] == 3
    assert int(out.std()) > 5


def test_brand_stamp_with_tagline(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "@aidev")
    monkeypatch.setattr(settings, "BRAND_TAGLINE", "AI shorts daily")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_brand_stamp(width=400, height=800)
    assert out is not None


def test_brand_stamp_renders_cta_chevron(monkeypatch):
    """Regression: the outro card used to render as just '@handle' on
    plain dark bg when no logo was configured, which made the last 1.5s
    of every video look like an unintentional black gap. The redesign
    adds a gradient, accent bars, a glowing wordmark, and a yellow
    SUBSCRIBE CTA — verify that the CTA's bright yellow pixels are
    present so we don't silently regress to the old look.
    """
    import numpy as np
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "@aidev")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_brand_stamp(width=400, height=800)
    assert out is not None
    # Sample the bottom band where the CTA lives (y=0.80..0.92).
    cta_band = out[int(800 * 0.80):int(800 * 0.93), :, :]
    # CTA fill is RGB (255, 232, 0) — look for pixels where R&G high, B low.
    yellow_mask = (
        (cta_band[..., 0] > 220) &
        (cta_band[..., 1] > 200) &
        (cta_band[..., 2] < 80)
    )
    assert int(yellow_mask.sum()) > 100, (
        "CTA yellow pixels missing — outro card may have regressed to "
        "the pre-redesign look (handle-only on dark bg)."
    )


def test_brand_stamp_has_accent_bars(monkeypatch):
    """The cyan→magenta accent bars are the brand colour anchor; assert
    a strip of bright pixels exists at the expected y positions."""
    import numpy as np
    from config import settings
    monkeypatch.setattr(settings, "CHANNEL_HANDLE", "@aidev")
    monkeypatch.setattr(wm, "_logo_path", lambda: None)
    out = wm.build_brand_stamp(width=400, height=800)
    assert out is not None
    # Top accent at y≈0.10, bottom at y≈0.78. Both should have rows where
    # the per-pixel intensity max is well above the dark gradient mean.
    bg_mean = float(out[:int(800 * 0.05), :, :].mean())  # very-top is dark
    for y_frac in (0.10, 0.78):
        y = int(800 * y_frac)
        # Scan a 5-px window for the accent strip.
        window = out[max(0, y - 2):y + 3, :, :]
        brightness = window.max(axis=2).mean()
        assert brightness > bg_mean + 30, (
            f"accent bar missing at y_frac={y_frac} (got {brightness:.1f}"
            f" vs bg {bg_mean:.1f})"
        )
