"""Tests for core.impact_frame — beat/hook-driven flash overlays."""
from __future__ import annotations

import numpy as np

from core import impact_frame as ifr


# ---------------------------------------------------------------- placement

def test_no_triggers_returns_empty():
    """Empty inputs → no moments. Guards against accidental flash on a
    short with no hook/outro/beats."""
    assert ifr.find_impact_moments(duration_s=20.0) == []


def test_hook_boundary_is_picked():
    """End-of-hook is a default trigger — there should be a flash at
    roughly hook_dur."""
    moments = ifr.find_impact_moments(duration_s=20.0, hook_dur=2.5)
    assert moments == [2.5]


def test_outro_boundary_lands_before_outro_start():
    """The outro flash fires ~0.4s BEFORE outro_start so it punches the
    transition INTO the outro card, not over it."""
    moments = ifr.find_impact_moments(
        duration_s=20.0, hook_dur=0.0, outro_start=17.5,
    )
    assert len(moments) == 1
    assert abs(moments[0] - 17.1) < 0.001


def test_beat_aligned_scene_cuts_only():
    """Scene cuts must coincide with a music beat (within 0.25s) to
    earn a flash — random visual cuts don't qualify."""
    # Scene cuts at 4.0 and 8.0; only 4.0 aligned with a beat.
    moments = ifr.find_impact_moments(
        duration_s=20.0,
        scene_starts=[0.0, 4.0, 8.0],
        beat_times=[1.0, 4.05, 12.0],  # beat near 4.0, not near 8.0
        min_gap_s=0.5,
    )
    # 4.0 made it; 8.0 did not.
    assert 4.0 in [round(m, 2) for m in moments]
    assert 8.0 not in [round(m, 2) for m in moments]


def test_skip_windows_block_flashes():
    """Hook overlay window (0..2.5) must absorb candidates inside it."""
    moments = ifr.find_impact_moments(
        duration_s=20.0,
        hook_dur=2.0,
        skip_windows=[(0.0, 2.5)],
    )
    assert moments == []


def test_min_gap_enforced():
    """Two candidates 0.5s apart → only the first survives."""
    moments = ifr.find_impact_moments(
        duration_s=20.0,
        hook_dur=2.0,
        outro_start=2.6,   # outro flash at ~2.2s — too close to hook flash
        min_gap_s=1.5,
    )
    assert len(moments) == 1


def test_max_per_video_caps_count():
    moments = ifr.find_impact_moments(
        duration_s=60.0,
        hook_dur=2.0,
        scene_starts=[6.0, 12.0, 24.0, 36.0, 48.0],
        beat_times=[6.0, 12.0, 24.0, 36.0, 48.0],
        min_gap_s=2.0,
        max_per_video=3,
    )
    assert len(moments) == 3


# ----------------------------------------------------------------- rendering

def test_render_flash_frame_shape_and_alpha():
    """Sanity: a flash frame is RGBA of the requested size and bright."""
    frame = ifr.render_flash_frame(width=1080, height=1920, intensity=0.9)
    assert frame.shape == (1920, 1080, 4)
    # White wash should make the centre near-fully-opaque white.
    cy, cx = 960, 540
    r, g, b, a = frame[cy, cx]
    assert r > 220 and g > 220 and b > 220
    assert a >= int(255 * 0.85)


def test_render_flash_intensity_zero_is_transparent():
    """intensity=0 + speedlines=0 → fully transparent frame."""
    frame = ifr.render_flash_frame(
        width=400, height=400, intensity=0.0, speedlines=0,
    )
    assert frame[:, :, 3].max() == 0


def test_render_flash_speedlines_off_keeps_uniform_alpha():
    """With speedlines=0 the alpha plane should be uniform = intensity * 255
    everywhere — no radial pattern."""
    frame = ifr.render_flash_frame(
        width=400, height=400, intensity=0.5, speedlines=0,
    )
    alpha = frame[:, :, 3]
    # All pixels should have the same alpha = 127 or 128.
    assert alpha.min() == alpha.max()


# ------------------------------------------------------------------ public

class _FakeImageClip:
    def __init__(self, frame): self.frame = frame
    def set_start(self, t): self.start = t; return self
    def set_duration(self, d): self.duration = d; return self
    def crossfadeout(self, d): return self


def test_build_overlays_emits_clips_for_moments():
    clips = ifr.build_overlays(
        ImageClip=_FakeImageClip,
        width=1080, height=1920, duration_s=20.0,
        hook_dur=2.5,
        outro_start=17.5,
        min_gap_s=2.0,
    )
    assert len(clips) == 2
    starts = sorted(c.start for c in clips)
    assert abs(starts[0] - 2.5) < 0.001
    assert abs(starts[1] - 17.1) < 0.001


def test_build_overlays_no_moments_returns_empty():
    # No hook, no outro, no beats → nothing to flash.
    clips = ifr.build_overlays(
        ImageClip=_FakeImageClip,
        width=1080, height=1920, duration_s=20.0,
    )
    assert clips == []
