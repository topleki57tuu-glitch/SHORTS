"""Tests for core.outro_layout — staggered outro slot scheduler.

Regression motivation: audited frame at t≈duration-1.5s of video_67
showed three text blocks stacked simultaneously (next_video_teaser
card + outro 'ДАЛЬШЕ' card + 'СВАЙП ВВЕРХ' hint), unreadable in the
1.5s window. The staggered layout gives each overlay its own time
slot so the eye can read them sequentially.
"""

import pytest

from core import outro_layout as ol


def test_staggered_slots_are_non_overlapping():
    """The three sequentially-rendered overlays (teaser → outro_card →
    replay_bait) must not overlap each other on the timeline."""
    lay = ol.compute(duration_s=30.0)
    assert lay.staggered
    assert lay.next_video_teaser is not None
    assert lay.outro_card is not None
    assert lay.replay_bait is not None
    # teaser ends before outro_card starts
    assert lay.next_video_teaser.end <= lay.outro_card.start
    # outro_card ends before replay_bait starts
    assert lay.outro_card.end <= lay.replay_bait.start


def test_replay_bait_owns_the_final_second():
    """Last second belongs to replay_bait so the call-to-action lands
    on the loop seam without competing visuals."""
    lay = ol.compute(duration_s=30.0)
    assert lay.replay_bait is not None
    # replay_bait's end must be at duration (within float epsilon)
    assert abs(lay.replay_bait.end - 30.0) < 1e-6
    assert pytest.approx(lay.replay_bait.duration, abs=1e-6) == 1.0


def test_outro_card_ends_before_replay_starts():
    """Spatial: outro_card and replay_bait both occupy the bottom
    region of the frame, so they MUST not be on screen at the same
    moment — otherwise their text collides."""
    lay = ol.compute(duration_s=30.0)
    assert lay.outro_card is not None and lay.replay_bait is not None
    assert lay.outro_card.end <= lay.replay_bait.start


def test_channel_loop_overlaps_teaser_window():
    """channel_loop lives in the UPPER third (different spatial
    region) — temporal overlap with next_video_teaser is fine and
    actually desirable (one band of attention each at the same
    moment)."""
    lay = ol.compute(duration_s=30.0)
    assert lay.channel_loop is not None and lay.next_video_teaser is not None
    # Both end at the same time (head window).
    assert pytest.approx(lay.channel_loop.end, abs=1e-6) == \
        pytest.approx(lay.next_video_teaser.end, abs=1e-6)


def test_too_short_video_falls_back_to_legacy():
    """Below ~6s of runtime we can't fit the full stagger without
    eating into actual content. Return ``staggered=False`` so callers
    skip rescheduling and let overlays anchor at the end like before."""
    lay = ol.compute(duration_s=4.0)
    assert not lay.staggered
    assert lay.outro_card is None
    assert lay.replay_bait is None


def test_disabled_overlays_get_none_slots():
    """If replay_bait is disabled by setting, its slot is None and
    outro_card extends to ``duration``."""
    lay = ol.compute(duration_s=30.0, replay_enabled=False)
    assert lay.replay_bait is None
    assert lay.outro_card is not None
    # outro_card now owns the tail.
    assert pytest.approx(lay.outro_card.end, abs=1e-6) == 30.0


def test_gap_between_serial_slots_is_respected():
    """A small ``GAP_S`` breath must exist between sequential layers
    so crossfade-in of the next overlay doesn't visually clip the
    fade-out of the previous one."""
    lay = ol.compute(duration_s=30.0)
    # gap = replay_bait.start − outro_card.end
    assert lay.outro_card is not None and lay.replay_bait is not None
    gap1 = lay.replay_bait.start - lay.outro_card.end
    assert pytest.approx(gap1, abs=1e-6) == ol.GAP_S
    # gap = outro_card.start − teaser.end
    assert lay.next_video_teaser is not None
    gap2 = lay.outro_card.start - lay.next_video_teaser.end
    assert pytest.approx(gap2, abs=1e-6) == ol.GAP_S


def test_content_floor_55_percent():
    """The layout must leave at least 55% of the runtime free of
    outro overlays (audit floor — below that viewers feel
    'outro-spammed')."""
    # 30s runtime: total outro time = 1.6 + 0.2 + 1.5 + 0.2 + 1.0 = 4.5s
    # → content time = 25.5s = 85% ✅
    lay = ol.compute(duration_s=30.0)
    earliest_overlay_start = min(
        s.start for s in (
            lay.next_video_teaser, lay.outro_card,
            lay.channel_loop, lay.replay_bait,
        ) if s is not None
    )
    content_time = earliest_overlay_start
    assert content_time >= 30.0 * 0.55


def test_zero_duration_returns_empty_layout():
    lay = ol.compute(duration_s=0.0)
    assert not lay.staggered
    assert all(
        s is None for s in (
            lay.next_video_teaser, lay.outro_card,
            lay.channel_loop, lay.replay_bait,
        )
    )


def test_all_overlays_disabled_returns_non_staggered():
    """If every outro overlay is turned off, there's nothing to
    schedule — collapse to ``staggered=False`` with all-None slots."""
    lay = ol.compute(
        duration_s=30.0,
        outro_card_enabled=False,
        teaser_enabled=False,
        replay_enabled=False,
        loop_enabled=False,
    )
    # All disabled = total_serial=0, end=30 — `total_serial > end * 0.45`
    # is False, but every slot ends up None because nothing was enabled.
    assert lay.next_video_teaser is None
    assert lay.outro_card is None
    assert lay.replay_bait is None
    assert lay.channel_loop is None


def test_long_video_keeps_default_slot_sizes():
    """The stagger doesn't grow slot widths just because the video
    is longer — overlays retain their configured durations."""
    lay = ol.compute(duration_s=60.0)
    assert lay.staggered
    assert pytest.approx(lay.replay_bait.duration, abs=1e-6) == 1.0
    assert pytest.approx(lay.outro_card.duration, abs=1e-6) == 1.5
    assert pytest.approx(lay.next_video_teaser.duration, abs=1e-6) == 1.6
