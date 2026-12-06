"""Tests for DB — time-grid extension of pattern_interrupt."""
from core import pattern_interrupt as pi


def test_grid_only_when_no_zones():
    """Cold start: empty zones + grid -> evenly spaced interrupts."""
    secs = pi.pick_interrupt_seconds(
        [], video_duration_s=20.0, grid_spacing_s=4.5,
    )
    assert len(secs) >= 3
    # All within bounds.
    assert all(0 < s < 20.0 for s in secs)
    # Spaced roughly grid_spacing_s apart.
    diffs = [secs[i + 1] - secs[i] for i in range(len(secs) - 1)]
    assert all(3.0 < d < 6.0 for d in diffs), diffs


def test_grid_disabled_returns_empty_when_no_zones():
    secs = pi.pick_interrupt_seconds(
        [], video_duration_s=20.0, grid_spacing_s=None,
    )
    assert secs == []


def test_zones_take_priority_over_grid():
    """A zone at 5s should be present; grid points within 1.5s must be skipped."""
    zones = [(5.0, 6.5, 4)]
    secs = pi.pick_interrupt_seconds(
        zones, video_duration_s=20.0, grid_spacing_s=4.5,
    )
    # The zone-derived second is around 5.4s (start + 0.1 + ZONE_PADDING).
    near_zone = [s for s in secs if 4.5 < s < 6.0]
    assert near_zone, f"zone-based second missing: {secs}"
    # No grid point within 1.5s of any zone-second.
    z_secs = near_zone
    for s in secs:
        if s in z_secs:
            continue
        assert all(abs(s - z) >= 1.5 for z in z_secs), \
            f"grid point {s} too close to zone {z_secs}"


def test_grid_respects_max_interrupts():
    secs = pi.pick_interrupt_seconds(
        [], video_duration_s=120.0, grid_spacing_s=4.5,
    )
    assert len(secs) <= pi.MAX_INTERRUPTS
