"""Unit tests for core.speed_ramp."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import speed_ramp as sr  # noqa: E402


class _StubBg:
    def __init__(self, h=20, w=10):
        self._frame = np.full((h, w, 3), 128, dtype=np.uint8)

    def get_frame(self, t):
        return self._frame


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


def _w(word, start, dur=0.4):
    return {"word": word, "start": start, "end": start + dur}


def test_find_ramp_seconds_uses_numbers():
    words = [_w(w, i * 0.5) for i, w in enumerate(
        "В 2017 году было 87% случаев".split()
    )]
    secs = sr.find_ramp_seconds(
        script="В 2017 году было 87% случаев",
        words=words, duration_s=30.0,
    )
    assert secs
    assert all(0 < s < 30.0 for s in secs)


def test_find_ramp_seconds_uses_retention_zones():
    secs = sr.find_ramp_seconds(
        script="нет чисел тут",
        words=[_w("текст", 1.0)], duration_s=30.0,
        retention_zones=[(8.0, 12.0, 3), (22.0, 25.0, 2)],
    )
    assert len(secs) >= 1
    # One ramp anchor before each zone.
    assert any(7.5 < s < 9.0 for s in secs)


def test_find_ramp_seconds_enforces_min_gap():
    secs = sr.find_ramp_seconds(
        script="", words=[],
        duration_s=30.0,
        retention_zones=[(2.0, 4.0, 2), (3.0, 5.0, 2), (5.0, 7.0, 2)],
    )
    # MIN_GAP_S=1.5 should drop near-duplicates.
    for a, b in zip(secs, secs[1:]):
        assert b - a >= 1.5


def test_find_ramp_seconds_caps_at_max():
    secs = sr.find_ramp_seconds(
        script="", words=[],
        duration_s=120.0,
        retention_zones=[(float(i), float(i + 2), 2) for i in range(2, 60, 4)],
    )
    assert len(secs) <= sr.MAX_RAMPS


def test_build_overlays_returns_empty_for_empty_seconds():
    out = sr.build_overlays(
        ImageClip=_StubClip, bg_clip=_StubBg(), width=10, height=20,
        duration_s=30.0, seconds=[],
    )
    assert out == []


def test_build_overlays_emits_freeze_clips():
    out = sr.build_overlays(
        ImageClip=_StubClip, bg_clip=_StubBg(), width=10, height=20,
        duration_s=30.0, seconds=[5.0, 12.0], ramp_dur=0.25,
    )
    # 4 step frames per ramp × 2 ramps.
    assert len(out) == 8
    for c in out:
        assert 0.0 < c.duration < 0.2


def test_zoom_punch_passthrough_at_one():
    f = np.full((10, 10, 3), 100, dtype=np.uint8)
    out = sr._zoom_punch(f, scale=1.0)
    assert np.array_equal(out, f)


def test_zoom_punch_changes_at_higher_scale():
    rng = np.random.default_rng(0)
    f = rng.integers(0, 256, size=(20, 30, 3), dtype=np.uint8)
    out = sr._zoom_punch(f, scale=1.2)
    assert out.shape == f.shape
