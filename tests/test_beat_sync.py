"""Tests for core.beat_sync — boundary snapping math.

We don't test `detect_beats()` (it requires librosa + a real audio
file). The interesting logic — which boundaries snap, how max_shift_s
and min_scene_s constrain — is all in `snap_durations()`.
"""
from __future__ import annotations

from core import beat_sync


def test_no_beats_returns_durs_unchanged():
    durs = [3.0, 4.0, 5.0]
    assert beat_sync.snap_durations(durs, beats=[]) == durs


def test_single_scene_returns_unchanged():
    assert beat_sync.snap_durations([10.0], beats=[1, 2, 3]) == [10.0]


def test_snaps_boundary_to_nearby_beat():
    # Boundaries at 3.0, 7.0, 12.0 (total). Beats just slightly off:
    # 2.85 (close to 3.0), 6.9 (close to 7.0), 11.5 (close to 12, but
    # 12 is the fixed end so won't snap).
    durs = [3.0, 4.0, 5.0]
    beats = [2.85, 6.9, 11.5]
    out = beat_sync.snap_durations(durs, beats, total=12.0, max_shift_s=0.4)
    # Boundary 1 snapped to 2.85 → first scene = 2.85.
    # Boundary 2 snapped to 6.9 → second scene = 6.9 - 2.85 = 4.05.
    assert abs(out[0] - 2.85) < 0.01
    assert abs(out[1] - 4.05) < 0.01
    # Total preserved.
    assert abs(sum(out) - 12.0) < 0.01


def test_max_shift_blocks_far_beat():
    durs = [3.0, 4.0, 5.0]
    # Only available beat is 1.0 — too far from 3.0 (|1-3|=2 > 0.4).
    beats = [1.0]
    out = beat_sync.snap_durations(durs, beats, total=12.0, max_shift_s=0.4)
    # First boundary stayed at 3.0 (no eligible beat).
    assert abs(out[0] - 3.0) < 0.01


def test_min_scene_floor_enforced():
    # Force a tight beat that would create a 0.3s scene-2.
    durs = [3.0, 4.0, 5.0]
    beats = [2.85, 3.0]  # boundary 2 snapped → very close to 2.85
    out = beat_sync.snap_durations(
        durs, beats, total=12.0, max_shift_s=2.0, min_scene_s=1.5,
    )
    # Scene 2 must be ≥ 1.5s.
    assert out[1] >= 1.5
    # Total preserved.
    assert abs(sum(out) - 12.0) < 0.01


def test_total_preserved_even_with_aggressive_snap():
    durs = [2.5, 3.5, 4.0, 2.0]
    beats = [2.4, 5.8, 9.9, 11.0]
    out = beat_sync.snap_durations(durs, beats, total=12.0, max_shift_s=0.5)
    assert abs(sum(out) - 12.0) < 0.01
    assert all(d > 0 for d in out)


def test_detect_beats_missing_file_returns_empty(tmp_path):
    assert beat_sync.detect_beats(tmp_path / "nope.mp3") == []


def test_detect_beats_tiny_file_returns_empty(tmp_path):
    p = tmp_path / "tiny.mp3"
    p.write_bytes(b"\x00" * 8)
    assert beat_sync.detect_beats(p) == []
