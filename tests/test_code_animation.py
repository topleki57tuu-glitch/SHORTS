"""
Tests for the typewriter fallback chain:

  1. ``compute_reveal_schedule`` produces n_frames matching duration ×
     fps, monotonic char-reveal, final frame always at full length.
  2. ``render_frames`` returns the right number of numpy arrays with
     the right shape.
  3. ``code_for_keyword.lookup`` finds curated snippets by alias /
     substring, returns None on a miss.
  4. ``make_typewriter_mp4`` actually writes a valid MP4 (smoke).
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest


# ---- schedule ----

def test_schedule_frame_count_matches_duration_and_fps():
    from core.code_animation import compute_reveal_schedule

    sch = compute_reveal_schedule("a\nb\nc", duration_s=4.0, fps=8)
    assert len(sch) == 32  # 4s × 8fps


def test_schedule_revealed_chars_monotonic():
    from core.code_animation import compute_reveal_schedule

    code = "line1\nline2\nline3"
    sch = compute_reveal_schedule(code, duration_s=3.0, fps=8)
    revealed = [s[0] for s in sch]
    assert revealed[0] >= 0
    # Monotonic non-decreasing.
    for a, b in zip(revealed, revealed[1:]):
        assert b >= a, f"reveal regressed: {a} -> {b}"
    # Final frame == full length, regardless of timing.
    assert revealed[-1] == len(code)


def test_schedule_holds_full_code_after_all_lines_revealed():
    """Once every line is on screen we should be on a static hold."""
    from core.code_animation import compute_reveal_schedule

    code = "x = 1"  # 1 line
    sch = compute_reveal_schedule(code, duration_s=4.0, fps=8, line_reveal_s=0.5)
    # After ~0.5s the whole line is revealed; remaining 3.5s should
    # all show the full length.
    full_idx = next(i for i, (n, _) in enumerate(sch) if n == len(code))
    assert all(s[0] == len(code) for s in sch[full_idx:])


def test_schedule_empty_code_returns_empty():
    from core.code_animation import compute_reveal_schedule

    assert compute_reveal_schedule("", duration_s=4.0) == []


def test_schedule_cursor_blinks():
    """Cursor state must toggle at the configured frequency, not be stuck."""
    from core.code_animation import compute_reveal_schedule

    sch = compute_reveal_schedule("x = 1", duration_s=4.0, fps=8)
    cursor_states = {s[1] for s in sch}
    assert cursor_states == {True, False}, "cursor must blink (both states present)"


# ---- frame renderer ----

def test_render_frames_shape_and_dtype():
    from core.code_animation import compute_reveal_schedule, render_frames

    code = "def f():\n    return 1"
    sch = compute_reveal_schedule(code, duration_s=2.0, fps=4)
    frames = render_frames(code, lang="python", schedule=sch, width=240, height=480)
    assert len(frames) == len(sch)
    assert all(isinstance(f, np.ndarray) for f in frames)
    assert all(f.shape == (480, 240, 3) for f in frames)
    assert all(f.dtype == np.uint8 for f in frames)


def test_render_frames_caches_duplicate_schedule_entries():
    """Two consecutive frames with the same (revealed, cursor_on) should
    yield identical numpy arrays — proves the memoisation kicks in."""
    from core.code_animation import render_frames

    # Hand-crafted schedule with two adjacent identical entries.
    schedule = [(3, True), (3, True), (5, False)]
    frames = render_frames("hello world", lang="python", schedule=schedule, width=240, height=320)
    assert len(frames) == 3
    # Identical entries → identical frames (np.array_equal).
    assert np.array_equal(frames[0], frames[1])
    # Different entry → different frame.
    assert not np.array_equal(frames[1], frames[2])


# ---- lookup ----

def test_lookup_finds_enumerate_by_alias():
    from core.code_for_keyword import lookup, reset_cache

    reset_cache()
    hit = lookup("enumerate function example")
    assert hit is not None
    assert hit["lang"] == "python"
    assert "enumerate" in hit["code"]


def test_lookup_finds_list_comprehension():
    from core.code_for_keyword import lookup, reset_cache

    reset_cache()
    hit = lookup("list comprehension demo")
    assert hit is not None
    assert "for" in hit["code"] and "in" in hit["code"]


def test_lookup_returns_none_for_non_matching_keyword():
    from core.code_for_keyword import lookup, reset_cache

    reset_cache()
    assert lookup("developer working on laptop") is None
    assert lookup("") is None
    assert lookup("   ") is None


def test_lookup_prefers_longer_more_specific_aliases():
    """`dict comprehension` should beat `comprehension` since it's more specific."""
    from core.code_for_keyword import lookup, reset_cache

    reset_cache()
    hit = lookup("dict comprehension")
    assert hit is not None
    assert hit["key"] == "dict_comprehension"


# ---- MP4 smoke ----

def test_make_typewriter_mp4_writes_valid_file(tmp_path):
    """End-to-end: produce a tiny MP4 and verify it lands on disk with
    non-trivial size. We don't decode the file (would need ffmpeg in
    the test sandbox); the size check + creation success is enough
    proof that imageio_ffmpeg accepted our frames."""
    from core.code_animation import make_typewriter_mp4

    out = tmp_path / "tw.mp4"
    p = make_typewriter_mp4(
        "x = 1\ny = x + 2",
        out_path=out,
        lang="python",
        duration_s=1.0,
        width=320, height=480,
        fps=4,
    )
    assert p.exists()
    assert p.stat().st_size > 500, "MP4 should not be empty"
