"""Tests for DC — word-burst overlay."""
from core import word_burst as wb


def test_burst_word_numbers():
    assert wb.is_burst_word("87%")
    assert wb.is_burst_word("100")
    assert wb.is_burst_word("3x")


def test_burst_word_caps_run():
    assert wb.is_burst_word("ВСЕ")
    assert wb.is_burst_word("NEVER")


def test_burst_word_emphasis_stems():
    assert wb.is_burst_word("никогда")
    assert wb.is_burst_word("Только")
    assert wb.is_burst_word("Finally")


def test_burst_word_negative():
    assert not wb.is_burst_word("обычное")
    assert not wb.is_burst_word("привет")
    assert not wb.is_burst_word("")


def test_pick_burst_words_respects_min_gap():
    words = [
        {"word": "никогда", "start": 1.0, "end": 1.4},
        {"word": "только", "start": 1.5, "end": 1.9},  # too close
        {"word": "впервые", "start": 4.0, "end": 4.4},  # ok
        {"word": "100%", "start": 4.5, "end": 5.0},     # too close
        {"word": "ВСЕ", "start": 7.0, "end": 7.4},      # ok
    ]
    out = wb.pick_burst_words(words, min_gap_s=1.5)
    assert [w["word"] for w in out] == ["никогда", "впервые", "ВСЕ"]


def test_pick_burst_words_caps_max():
    words = [
        {"word": f"{i+1}", "start": i * 2.0, "end": i * 2.0 + 0.3}
        for i in range(20)
    ]
    out = wb.pick_burst_words(words, max_n=4)
    assert len(out) == 4


# --- Regression: bursts colliding with hook / outro overlays. ---

def test_pick_burst_words_skips_hook_window():
    """Bursts inside the hook overlay window get clipped mid-animation
    by the downstream trim — filter them upfront so we don't even
    render them."""
    words = [
        {"word": "100%", "start": 1.2, "end": 1.6},   # inside hook (0..2.5)
        {"word": "никогда", "start": 4.0, "end": 4.4},  # safe
    ]
    out = wb.pick_burst_words(
        words, skip_windows=[(0.0, 2.5)],
    )
    assert [w["word"] for w in out] == ["никогда"]


def test_pick_burst_words_skips_outro_window():
    """Same logic at the END: a burst whose tail falls inside the
    staggered outro window is rejected."""
    words = [
        {"word": "никогда", "start": 5.0, "end": 5.4},  # safe
        # burst at 28.7s with 0.42s dur → ends at 29.12s, INSIDE outro [28.5, 30].
        {"word": "ВСЕ", "start": 28.7, "end": 29.0},
    ]
    out = wb.pick_burst_words(
        words, skip_windows=[(28.5, 30.0)], burst_dur=0.42,
    )
    assert [w["word"] for w in out] == ["никогда"]


def test_pick_burst_words_burst_overlapping_skip_window_start():
    """Edge case: burst STARTS just before a skip window but its TAIL
    crosses into it — must still be rejected."""
    words = [
        # start=28.4, end=28.4+0.42=28.82 → overlaps [28.5, 30].
        {"word": "100", "start": 28.4, "end": 28.7},
    ]
    out = wb.pick_burst_words(
        words, skip_windows=[(28.5, 30.0)], burst_dur=0.42,
    )
    assert out == []


def test_pick_burst_words_no_skip_windows_keeps_legacy_behaviour():
    """When ``skip_windows`` is None or empty, behaviour matches the
    pre-fix code — no filtering by window."""
    words = [
        {"word": "100%", "start": 1.0, "end": 1.4},
        {"word": "никогда", "start": 5.0, "end": 5.4},
    ]
    out = wb.pick_burst_words(words)
    assert len(out) == 2
    out_empty = wb.pick_burst_words(words, skip_windows=[])
    assert len(out_empty) == 2


def test_pick_burst_words_exclude_numbers_drops_digits():
    """When ``exclude_numbers=True`` (set by the composer whenever
    number_callout is also active) digit-bearing tokens are skipped
    so the two layers don't double-pop on the same word."""
    words = [
        {"word": "87%", "start": 4.0, "end": 4.4},
        {"word": "никогда", "start": 6.0, "end": 6.4},
        {"word": "2017", "start": 8.0, "end": 8.4},
        {"word": "ВСЕ", "start": 10.0, "end": 10.4},
    ]
    out = wb.pick_burst_words(words, exclude_numbers=True)
    assert [w["word"] for w in out] == ["никогда", "ВСЕ"]
    # Without the flag, all four would burst.
    out_legacy = wb.pick_burst_words(words, exclude_numbers=False)
    assert len(out_legacy) == 4


def test_lowercase_vse_no_longer_fires_burst():
    """Regression: ``все`` / ``всех`` / ``всё`` are common neutral
    Russian words — used to fire a burst on every occurrence.
    Removed from emphasis stems; the all-caps form ``ВСЕ`` still
    triggers via the separate ALL-CAPS rule."""
    assert not wb.is_burst_word("все")
    assert not wb.is_burst_word("всех")
    assert not wb.is_burst_word("всё")
    # All-caps still emphatic.
    assert wb.is_burst_word("ВСЕ")
    assert wb.is_burst_word("ВСЕХ")


def test_render_burst_frame_returns_array():
    arr = wb.render_burst_frame(word="ВСЕ", width=1080, height=1920)
    assert arr.shape == (1920, 1080, 4)
    assert arr.dtype.name == "uint8"
