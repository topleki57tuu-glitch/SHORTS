"""Tests for the new render-correctness checks in core.quality_gate (PP)."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import quality_gate as qg  # noqa: E402


# ----- _check_first_frame -----

class _StubClip:
    def __init__(self, frame):
        self._frame = frame

    def get_frame(self, t):
        return self._frame


def test_first_frame_rejects_black():
    clip = _StubClip(np.zeros((10, 10, 3), dtype=np.uint8))
    reason = qg._check_first_frame(clip, dur=20.0)
    assert reason is not None
    assert "dark" in reason.lower()


def test_first_frame_rejects_flat_color():
    # Solid bright color → high brightness, zero variance.
    flat = np.full((10, 10, 3), 200, dtype=np.uint8)
    reason = qg._check_first_frame(clip := _StubClip(flat), dur=20.0)
    assert reason is not None
    assert "flat color" in reason.lower()


def test_first_frame_accepts_textured():
    rng = np.random.default_rng(0)
    frame = rng.integers(0, 256, size=(10, 10, 3), dtype=np.uint8)
    assert qg._check_first_frame(_StubClip(frame), dur=20.0) is None


# ----- _duplicate_ratio -----

def test_duplicate_ratio_zero_for_distinct():
    rng = np.random.default_rng(1)
    samples = [rng.integers(0, 256, size=(8, 8, 3), dtype=np.uint8)
               for _ in range(5)]
    ratio = qg._duplicate_ratio(samples)
    assert ratio == 0.0


def test_duplicate_ratio_one_for_identical():
    f = np.full((8, 8, 3), 128, dtype=np.uint8)
    samples = [f] * 5
    assert qg._duplicate_ratio(samples) == 1.0


def test_duplicate_ratio_partial():
    f = np.full((4, 4, 3), 128, dtype=np.uint8)
    rng = np.random.default_rng(2)
    distinct = rng.integers(0, 256, size=(4, 4, 3), dtype=np.uint8)
    # Pattern: f, f, distinct, f, f -> 3 duplicate pairs of 4
    samples = [f, f, distinct, f, f]
    ratio = qg._duplicate_ratio(samples)
    assert 0.4 < ratio < 0.8


def test_duplicate_ratio_handles_empty():
    assert qg._duplicate_ratio([]) == 0.0
    assert qg._duplicate_ratio([np.zeros((2, 2, 3))]) == 0.0
