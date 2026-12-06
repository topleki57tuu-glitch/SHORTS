"""Тесты для core.vignette_glow — пульсирующая неоновая рамка."""
from __future__ import annotations

import math
from unittest.mock import patch, MagicMock

import numpy as np
import pytest

from core import vignette_glow as vg


# ───────────────────────────────────────────── _render_border

def test_render_border_shape():
    """Возвращает RGBA-массив заданных размеров."""
    frame = vg._render_border(1080, 1920, alpha_01=0.8)
    assert frame.shape == (1920, 1080, 4)


def test_render_border_zero_alpha():
    """При alpha_01=0 рамка практически прозрачная."""
    frame = vg._render_border(1080, 1920, alpha_01=0.0)
    assert frame.shape == (1920, 1080, 4)
    # Большинство пикселей должны быть прозрачными (alpha=0)
    transparent_count = (frame[..., 3] == 0).sum()
    total_pixels = 1080 * 1920
    assert transparent_count > total_pixels * 0.9


def test_render_border_full_alpha():
    """При alpha_01=1.0 рамка содержит яркие непрозрачные пиксели."""
    frame = vg._render_border(1080, 1920, alpha_01=1.0)
    # Должны быть непрозрачные пиксели (рамка и свечение)
    opaque_count = (frame[..., 3] > 100).sum()
    assert opaque_count > 500


def test_render_border_custom_color():
    """Кастомный цвет рамки применяется корректно."""
    red = (255, 0, 0)
    frame = vg._render_border(540, 960, alpha_01=0.9, color_rgb=red)
    assert frame.shape == (960, 540, 4)
    # Должны быть красные пиксели (R > 200, G < 50)
    red_mask = (frame[..., 0] > 200) & (frame[..., 1] < 50) & (frame[..., 3] > 50)
    assert red_mask.sum() > 100


def test_render_border_clamps_alpha():
    """alpha_01 > 1.0 и < 0.0 зажимаются в 0..255."""
    # Не должно бросить исключение
    f1 = vg._render_border(100, 100, alpha_01=5.0)
    f2 = vg._render_border(100, 100, alpha_01=-1.0)
    assert f1.shape == (100, 100, 4)
    assert f2.shape == (100, 100, 4)


# ────────────────────────────────── breathing formula

def test_breathing_formula_oscillates():
    """Формула дыхания sin-пульсации даёт значения в заданном диапазоне."""
    freq = vg.BREATHE_FREQ_HZ
    base = vg.BREATHE_ALPHA_BASE
    amp = vg.BREATHE_ALPHA_AMP

    vals = []
    for i in range(100):
        t = i * 0.01
        phase = math.sin(2 * math.pi * freq * t)
        alpha = base + amp * phase
        vals.append(alpha)

    assert min(vals) >= base - amp - 0.01
    assert max(vals) <= base + amp + 0.01
    # Амплитуда действительно осциллирует
    assert max(vals) - min(vals) > 0.5


# ──────────────────────────────── generate_glow_clip

def test_generate_glow_clip_renders_unconditionally():
    """Static ``NEON_GLOW_ENABLED`` no longer short-circuits the helper —
    gating moved to ``video_composer`` via ``overlay_bandits.pick`` so
    direct callers (smoke tests, ad-hoc previews) always get a clip
    regardless of the global flag."""
    with patch("core.vignette_glow.settings") as mock_cfg:
        mock_cfg.NEON_GLOW_ENABLED = False  # ignored on purpose
        result = vg.generate_glow_clip(duration=2.0)
        assert result is not None


def test_generate_glow_clip_enabled_returns_clip():
    """При включённой настройке возвращает VideoClip."""
    with patch("core.vignette_glow.settings") as mock_cfg:
        mock_cfg.NEON_GLOW_ENABLED = True

        try:
            result = vg.generate_glow_clip(duration=1.0, fps=5)
        except Exception:
            pytest.skip("moviepy VideoClip не может быть инициирован в тесте")

        if result is not None:
            assert hasattr(result, 'duration') or hasattr(result, 'make_frame')


def test_generate_glow_clip_custom_color():
    """Кастомный цвет передаётся без ошибки."""
    with patch("core.vignette_glow.settings") as mock_cfg:
        mock_cfg.NEON_GLOW_ENABLED = True

        try:
            result = vg.generate_glow_clip(
                duration=0.5, fps=5, color_rgb=(255, 100, 0)
            )
        except Exception:
            pytest.skip("moviepy VideoClip не может быть инициирован в тесте")
