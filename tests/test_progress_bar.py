"""Tests for core.progress_bar — overlay clip construction."""
from __future__ import annotations

from unittest.mock import MagicMock

from core import progress_bar


def _stub_color_clip():
    """Return a ColorClip stand-in that records construction kwargs and
    chains all the moviepy fluent setters."""
    instances = []

    class _Stub:
        def __init__(self, size, color):
            self.size = size
            self.color = color
            self.opacity = None
            self.position = None
            self.duration = None
            self.resize_fn = None
            instances.append(self)

        def set_opacity(self, o):
            self.opacity = o
            return self

        def set_position(self, p):
            self.position = p
            return self

        def set_duration(self, d):
            self.duration = d
            return self

        def resize(self, fn):
            self.resize_fn = fn
            return self

    return _Stub, instances


def test_build_overlays_returns_two_clips():
    Stub, _ = _stub_color_clip()
    out = progress_bar.build_overlays(
        ColorClip=Stub, width=1080, height=1920, duration=30.0,
    )
    assert len(out) == 2  # track + fill


def test_track_full_width_fill_uses_resize_lambda():
    Stub, instances = _stub_color_clip()
    progress_bar.build_overlays(
        ColorClip=Stub, width=1080, height=1920, duration=30.0,
    )
    track, fill = instances
    assert track.size == (1080, progress_bar.DEFAULT_HEIGHT_PX)
    # Fill must define a width-by-time function.
    assert fill.resize_fn is not None
    # At t=0 width must be ≥ 1, at end ≈ full width.
    w0, _ = fill.resize_fn(0.0)
    w_end, _ = fill.resize_fn(30.0)
    assert w0 >= 1
    assert w_end == 1080


def test_resize_fn_clamps_overflow():
    Stub, instances = _stub_color_clip()
    progress_bar.build_overlays(
        ColorClip=Stub, width=1080, height=1920, duration=10.0,
    )
    fill = instances[1]
    # t past duration must not exceed full width.
    w, _ = fill.resize_fn(99.0)
    assert w == 1080


def test_zero_duration_returns_empty():
    Stub, _ = _stub_color_clip()
    assert progress_bar.build_overlays(
        ColorClip=Stub, width=1080, height=1920, duration=0,
    ) == []


def test_failure_in_constructor_softfails():
    def Bad(*a, **kw):
        raise RuntimeError("no ffmpeg")
    out = progress_bar.build_overlays(
        ColorClip=Bad, width=1080, height=1920, duration=30,
    )
    assert out == []
