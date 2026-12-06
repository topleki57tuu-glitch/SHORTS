"""Unit tests for core.replay_bait (CF)."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import replay_bait as rb  # noqa: E402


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


def test_render_frame_returns_rgba():
    f = rb.render_frame(text="Посмотри ещё раз", width=720, height=1280)
    assert f.shape == (1280, 720, 4)
    # Box should have *some* opaque pixels.
    assert (f[..., 3] > 0).any()


def test_build_overlay_attaches_to_last_seconds():
    out = rb.build_overlay(
        ImageClip=_StubClip, width=720, height=1280,
        duration_s=30.0, script="Тест на русском",
    )
    assert out is not None
    assert abs(out.start - 29.0) < 1e-6
    assert abs(out.duration - 1.0) < 1e-6


def test_build_overlay_skips_short_video():
    out = rb.build_overlay(
        ImageClip=_StubClip, width=720, height=1280,
        duration_s=0.5, script="x",
    )
    assert out is None


def test_lang_detection_russian():
    assert rb._is_russian("Это тест") is True


def test_lang_detection_english():
    assert rb._is_russian("This is a test, plain ASCII.") is False


def test_render_frame_too_long_text_still_renders():
    f = rb.render_frame(text="x" * 200, width=720, height=1280)
    # Just verify it didn't crash and produces a valid array.
    assert isinstance(f, np.ndarray)
    assert f.shape[2] == 4
