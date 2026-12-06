"""Unit tests for core.loop_ending."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import loop_ending as le  # noqa: E402


class _StubBg:
    def __init__(self, h=20, w=10):
        self.frame_at_zero = np.full((h, w, 3), 200, dtype=np.uint8)

    def get_frame(self, t):
        return self.frame_at_zero


class _StubClip:
    def __init__(self, frame):
        self.frame = frame
        self.start = 0.0
        self.duration = 0.0

    def set_start(self, t):
        self.start = t
        return self

    def set_duration(self, d):
        self.duration = d
        return self

    def crossfadein(self, _):
        return self


def test_build_overlay_returns_clip_with_correct_start():
    out = le.build_overlay(
        ImageClip=_StubClip, bg_clip=_StubBg(),
        width=10, height=20, duration_s=10.0, loop_dur=0.45,
    )
    assert out is not None
    assert abs(out.start - (10.0 - 0.45)) < 1e-6
    assert abs(out.duration - 0.45) < 1e-6


def test_build_overlay_short_video_returns_none():
    out = le.build_overlay(
        ImageClip=_StubClip, bg_clip=_StubBg(),
        width=10, height=20, duration_s=0.5, loop_dur=0.45,
    )
    assert out is None


def test_build_overlay_when_bg_fails():
    class _BrokenBg:
        def get_frame(self, t):
            raise RuntimeError("no frame")
    out = le.build_overlay(
        ImageClip=_StubClip, bg_clip=_BrokenBg(),
        width=10, height=20, duration_s=10.0,
    )
    assert out is None


def test_zoom_frame_is_identity_at_one():
    f = np.full((10, 10, 3), 100, dtype=np.uint8)
    assert np.array_equal(le._zoom_frame(f, 1.0), f)


def test_zoom_frame_shape_preserved_at_higher_scale():
    rng = np.random.default_rng(0)
    f = rng.integers(0, 256, size=(20, 30, 3), dtype=np.uint8)
    out = le._zoom_frame(f, 1.05)
    assert out.shape == f.shape
