"""Unit tests for core.pattern_interrupt."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import pattern_interrupt as pi  # noqa: E402


class _StubClip:
    """Minimal moviepy.ImageClip stand-in for tests."""
    def __init__(self, frame):
        self.frame = frame
        self.start = 0.0
        self.duration = 0.0
        self.opacity = 1.0

    def set_start(self, t):
        self.start = t
        return self

    def set_duration(self, d):
        self.duration = d
        return self

    def set_opacity(self, o):
        self.opacity = o
        return self


def test_render_flash_returns_solid_frame():
    f = pi.render_interrupt("flash", 64, 128)
    assert f.shape == (128, 64, 3)
    # Solid color → zero std per channel across pixels (every pixel identical).
    per_channel_std = f.reshape(-1, 3).std(axis=0)
    assert per_channel_std.max() < 1e-6


def test_render_glitch_has_high_variance():
    f = pi.render_interrupt("glitch", 64, 128)
    assert f.shape == (128, 64, 3)
    # Glitch noise → high variance.
    assert int(f.std()) > 30


def test_pick_interrupt_seconds_skips_late_zones():
    zones = [(2.0, 4.0, 3), (10.0, 14.0, 2), (44.0, 46.0, 2)]
    out = pi.pick_interrupt_seconds(zones, video_duration_s=45.0)
    assert 2.1 in out
    assert 10.1 in out
    # Last zone is too close to the end → dropped.
    assert all(t < 44.7 for t in out)


def test_pick_interrupt_caps_count():
    zones = [(float(i), float(i + 2), 2) for i in range(2, 30, 4)]
    out = pi.pick_interrupt_seconds(zones, video_duration_s=60.0, max_interrupts=3)
    assert len(out) == 3


def test_build_overlays_no_zones_returns_empty():
    clips = pi.build_overlays(
        ImageClip=_StubClip, width=80, height=160, duration_s=30.0, zones=[],
        grid_spacing_s=None,
    )
    assert clips == []


def test_build_overlays_places_clips():
    zones = [(5.0, 7.0, 3), (18.0, 22.0, 2)]
    clips = pi.build_overlays(
        ImageClip=_StubClip, width=80, height=160, duration_s=30.0, zones=zones,
        grid_spacing_s=None,
    )
    assert len(clips) == 2
    # Sorted, first earlier.
    assert clips[0].start < clips[1].start
    # Duration roughly the configured 80ms.
    assert all(0.04 <= c.duration <= 0.12 for c in clips)
