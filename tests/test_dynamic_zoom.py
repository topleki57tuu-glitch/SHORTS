"""Tests for core.dynamic_zoom — sentence-boundary scale-cut zoom.

Coverage:
  - Sentence-boundary detection via punctuation + pause-gap.
  - Min-gap enforcement (no flickering).
  - Max-cuts cap.
  - Zoom schedule alternation (odd=zoomed, even=normal, first=normal).
  - Crop-zoom frame transform produces correct shape & dtype.
  - End-to-end apply_dynamic_zoom returns (clip, n_cuts).
  - Fail-soft: empty words / errors during transform.
"""
from __future__ import annotations

import numpy as np
import pytest

from core import dynamic_zoom as dz


# ─────────────────────── Boundary detection ────────────────────────────────

def _w(word, start, end):
    return {"word": word, "start": start, "end": end}


def test_detect_boundaries_via_punctuation():
    words = [
        _w("Hello.",  0.0, 0.5),
        _w("World",   0.6, 1.1),    # boundary at 0.6 (start of next word)
        _w("again!",  1.2, 1.8),
        _w("More",    3.0, 3.5),    # boundary at 3.0
        _w("text",    3.6, 4.0),
    ]
    bounds = dz.detect_sentence_boundaries(words, min_sentence_s=0.1)
    # Filters min_sentence_s ≥ 0.1 + t > 0.5 → both 0.6 and 3.0 qualify.
    assert 0.6 in bounds
    assert 3.0 in bounds


def test_detect_boundaries_via_pause_gap():
    """Long silence between two words (no punctuation) is also a boundary."""
    words = [
        _w("first",  0.0, 0.5),
        _w("word",   0.6, 1.0),
        _w("after",  2.5, 3.0),     # 1.5s gap → pause boundary at 2.5
        _w("pause",  3.1, 3.6),
    ]
    bounds = dz.detect_sentence_boundaries(words, min_sentence_s=0.1,
                                           pause_gap_s=0.4)
    assert 2.5 in bounds


def test_min_sentence_gap_filters_flicker():
    """Two boundaries closer than min_sentence_s → only first survives."""
    words = [
        _w("Stop.",   0.0, 0.5),
        _w("Go.",     0.6, 1.0),    # boundary at 0.6
        _w("Wait.",   1.1, 1.5),    # boundary at 1.1 — too close, drop
        _w("Really.", 3.2, 3.8),    # boundary at 3.2 — OK (2.6s gap from 0.6)
        _w("More",    3.9, 4.2),
    ]
    bounds = dz.detect_sentence_boundaries(words, min_sentence_s=2.0)
    assert 0.6 in bounds
    assert 1.1 not in bounds, "boundary too close to previous must be dropped"
    assert 3.2 in bounds


def test_max_cuts_cap():
    """Honours max_cuts ceiling even if more boundaries exist."""
    words = []
    t = 0.0
    for i in range(20):
        words.append(_w(f"line{i}.", t, t + 0.4))
        words.append(_w("next",     t + 2.5, t + 2.9))
        t += 3.0
    bounds = dz.detect_sentence_boundaries(words, min_sentence_s=2.0,
                                           max_cuts=5)
    assert len(bounds) == 5


def test_empty_words_returns_empty():
    assert dz.detect_sentence_boundaries([]) == []
    assert dz.detect_sentence_boundaries([_w("solo", 0, 1)]) == []


# ─────────────────────── Zoom schedule ─────────────────────────────────────

def test_schedule_alternates_starting_normal():
    """First segment (before first boundary) must be 1.0x — protect hook."""
    schedule = dz.build_zoom_schedule(
        boundaries=[3.0, 6.0, 9.0],
        duration_s=12.0,
        zoom_amount=1.12,
    )
    # 4 segments: [0,3]=1.0, [3,6]=1.12, [6,9]=1.0, [9,12]=1.12
    assert len(schedule) == 4
    assert schedule[0] == (0.0, 3.0, 1.0)
    assert schedule[1] == (3.0, 6.0, 1.12)
    assert schedule[2] == (6.0, 9.0, 1.0)
    assert schedule[3] == (9.0, 12.0, 1.12)


def test_schedule_empty_on_no_boundaries():
    assert dz.build_zoom_schedule([], duration_s=10.0) == []


def test_schedule_final_segment_to_duration():
    """Last boundary < duration_s → final segment extends to end."""
    schedule = dz.build_zoom_schedule([5.0], duration_s=10.0,
                                      zoom_amount=1.15)
    assert schedule[-1] == (5.0, 10.0, 1.15)


# ─────────────────────── Crop-zoom transform ───────────────────────────────

def test_crop_zoom_returns_same_shape():
    frame = np.full((100, 80, 3), 128, dtype=np.uint8)
    out = dz._crop_zoom(frame, 1.12)
    assert out.shape == frame.shape
    assert out.dtype == np.uint8


def test_crop_zoom_unity_is_identity():
    """zoom <= 1.001 → frame returned unchanged (avoids redundant resize)."""
    frame = np.random.RandomState(0).randint(0, 255, (50, 50, 3),
                                             dtype=np.uint8)
    out = dz._crop_zoom(frame, 1.0)
    assert out is frame, "zoom=1.0 must be a no-op identity"


def test_crop_zoom_actually_zooms_center():
    """At zoom>1 the center pixel value should approximately survive
    (it's near the centroid of the cropped region)."""
    # Build a frame with a distinctive center pixel.
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    frame[50, 50] = [255, 0, 0]  # red dot at center
    out = dz._crop_zoom(frame, 1.5)
    # After 1.5x zoom, the red dot is still near the centroid of the output.
    # We just check it's a valid frame and the center area is non-zero.
    assert out.shape == frame.shape
    center_region = out[40:60, 40:60].sum()
    assert center_region > 0, "zoom must preserve center content"


# ─────────────────────── make_transform end-to-end ─────────────────────────

def test_make_transform_returns_none_on_empty_schedule():
    fn, n = dz.make_transform(boundaries=[], duration_s=10.0)
    assert fn is None
    assert n == 0


def test_make_transform_applies_correct_zoom_per_segment():
    """Driver: call the transform at several timestamps and verify the
    zoom level used. We do this by patching _crop_zoom to record calls."""
    bounds = [2.0, 5.0]
    fn, n = dz.make_transform(bounds, duration_s=8.0, zoom_amount=1.20)
    assert fn is not None
    assert n == 1  # only one zoomed segment between 2 and 5

    seen_zooms: list[float] = []

    def _spy(frame, zoom):
        seen_zooms.append(round(zoom, 3))
        return frame

    base = np.zeros((20, 20, 3), dtype=np.uint8)
    base[5:15, 5:15] = 200  # non-uniform so frame.ndim==3, shape>=4

    def get_frame(t):
        return base.copy()

    # Patch _crop_zoom in the module under test.
    orig = dz._crop_zoom
    dz._crop_zoom = _spy
    try:
        fn(get_frame, 0.5)  # segment 1 → 1.0
        fn(get_frame, 3.0)  # segment 2 → 1.20
        fn(get_frame, 6.0)  # segment 3 → 1.0
        fn(get_frame, 9.9)  # past end → last segment zoom (1.0)
    finally:
        dz._crop_zoom = orig

    assert seen_zooms == [1.0, 1.20, 1.0, 1.0]


# ─────────────────────── apply_dynamic_zoom integration ────────────────────

class _FakeClip:
    """Minimal moviepy VideoClip stand-in with .fl()."""

    def __init__(self):
        self.fl_called_with = None

    def fl(self, fn):
        self.fl_called_with = fn
        new = _FakeClip()
        new._wrapped = fn
        return new


def test_apply_returns_original_on_empty_words():
    clip = _FakeClip()
    out, n = dz.apply_dynamic_zoom(clip, words=None, duration_s=10.0)
    assert out is clip
    assert n == 0
    assert clip.fl_called_with is None, "must not wrap clip when no words"


def test_apply_returns_original_when_no_boundaries():
    """Words exist but no sentence boundaries → no wrapping."""
    clip = _FakeClip()
    # Tiny script with no punctuation and tight word spacing.
    words = [_w("one", 0, 0.5), _w("two", 0.5, 1.0)]
    out, n = dz.apply_dynamic_zoom(clip, words=words, duration_s=2.0,
                                   min_sentence_s=10.0)
    assert out is clip
    assert n == 0


def test_apply_wraps_clip_with_real_boundaries():
    clip = _FakeClip()
    words = [
        _w("First.",  0.0, 0.5),
        _w("Second",  0.6, 1.0),
        _w("third.",  1.1, 1.5),
        _w("Fourth",  3.5, 4.0),
        _w("more.",   4.1, 4.5),
        _w("End",     7.0, 7.5),
    ]
    out, n = dz.apply_dynamic_zoom(clip, words=words, duration_s=10.0,
                                   zoom_amount=1.15, min_sentence_s=1.5)
    assert out is not clip, "must return wrapped clip"
    assert clip.fl_called_with is not None
    assert n >= 1, "at least one zoom-cut expected"


def test_apply_failsoft_on_internal_error():
    """If transform construction explodes, we get original clip back."""
    clip = _FakeClip()

    def _boom(*a, **kw):
        raise RuntimeError("synthetic")

    orig = dz.detect_sentence_boundaries
    dz.detect_sentence_boundaries = _boom
    try:
        words = [_w("x.", 0, 0.5), _w("y", 0.6, 1.0)]
        out, n = dz.apply_dynamic_zoom(clip, words=words, duration_s=5.0)
    finally:
        dz.detect_sentence_boundaries = orig

    assert out is clip
    assert n == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
