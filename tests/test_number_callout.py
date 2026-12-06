"""Unit tests for core.number_callout."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import number_callout as nc  # noqa: E402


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

    def fx(self, *_a, **_kw): return self
    def crossfadein(self, _): return self
    def crossfadeout(self, _): return self


def _w(word, start, dur=0.4):
    return {"word": word, "start": start, "end": start + dur}


def test_find_numbers_percentages():
    nums = nc.find_numbers("87% программистов делают эту ошибку")
    assert "87%" in nums


def test_find_numbers_currency_year_count():
    nums = nc.find_numbers("В 2017 Google инвестировал $1.2B в проект")
    # Token list may normalise spacing; just check the digits show up.
    flat = " ".join(nums)
    assert "2017" in flat
    assert "1.2" in flat or "$1.2B" in flat or "1,2" in flat


def test_find_numbers_dedup():
    nums = nc.find_numbers("87% и снова 87% и опять 87%")
    assert nums == ["87%"]


def test_find_numbers_ignores_short_digits():
    # Very short stand-alone numbers under the regex floor.
    nums = nc.find_numbers("Я хочу 1 яблоко")
    assert "1" not in nums  # \d{2,} threshold


def test_match_number_to_word_finds_index():
    words = [_w(w, i * 0.3) for i, w in enumerate("В 2017 году Google".split())]
    idx = nc.match_number_to_word("2017", words)
    assert idx == 1


def test_match_number_returns_none_when_absent():
    words = [_w(w, i * 0.3) for i, w in enumerate("ничего особенного не было".split())]
    assert nc.match_number_to_word("2017", words) is None


def test_render_callout_frame_shape():
    img = nc.render_callout_frame("87%", width=120, height=240)
    assert img.shape == (240, 120, 4)
    # Has visible content (non-zero alpha somewhere).
    assert int(img[..., 3].max()) > 0


def test_build_overlays_returns_empty_without_words():
    clips = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% программистов",
        words=None,
        width=120, height=240, duration_s=20.0,
    )
    assert clips == []


def test_build_overlays_places_matched_callouts():
    words = [_w(w, i * 0.4) for i, w in enumerate(
        "Сегодня 87% всех инженеров в 2017 году ошибались".split()
    )]
    clips = nc.build_overlays(
        ImageClip=_StubClip,
        script="Сегодня 87% всех инженеров в 2017 году ошибались",
        words=words,
        width=200, height=400, duration_s=20.0,
    )
    assert 1 <= len(clips) <= 2
    # All starts within the timeline.
    for c in clips:
        assert 0 <= c.start < 20.0


def test_build_overlays_respects_min_gap():
    """Two adjacent numbers within MIN_GAP_S should collapse to one."""
    words = [_w(w, i * 0.2) for i, w in enumerate(
        "87% и сразу 50% подряд цифры".split()
    )]
    clips = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% и сразу 50% подряд цифры",
        words=words,
        width=200, height=400, duration_s=20.0,
    )
    # Only the first should land due to the gap rule.
    assert len(clips) == 1


def test_build_overlays_caps_at_max():
    words = []
    parts = []
    for i, n in enumerate(["10%", "20%", "30%", "40%", "50%", "60%"]):
        # word starts spaced > MIN_GAP_S apart so all qualify by gap.
        words.append(_w(n.replace("%", ""), i * 2.0))
        parts.append(n)
    script = " ".join(parts)
    clips = nc.build_overlays(
        ImageClip=_StubClip, script=script, words=words,
        width=200, height=400, duration_s=20.0,
    )
    assert len(clips) <= nc.MAX_CALLOUTS


# --- Regression: callouts colliding with hook / outro overlays. ---

def test_build_overlays_skips_hook_window():
    """A callout whose word lands inside the hook overlay window
    must be skipped — the hook card hides everything underneath."""
    # "87%" at t=1.0s falls inside the hook (0..2.5).
    words = [
        _w("87%", 1.0),
        _w("слов", 1.4),
        _w("и", 1.8),
        _w("ещё", 2.2),
        _w("показатель", 4.5),
        _w("50%", 5.0),
    ]
    clips = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% слов и ещё показатель 50%",
        words=words,
        width=200, height=400, duration_s=20.0,
        skip_windows=[(0.0, 2.5)],
    )
    # Only the 50% at t=5s should land. 87% at t=1s is inside hook.
    assert len(clips) == 1
    assert clips[0].start >= 4.0


def test_build_overlays_skips_outro_window():
    """Callout whose visible window crosses the staggered outro slot
    must be dropped to avoid the bouncing-text being clipped
    mid-flight by the outro card."""
    words = [
        _w("87%", 5.0),
        _w("процентов", 5.4),
        _w("в", 18.7),
        _w("2017", 19.0),  # callout 19.0..19.6 overlaps outro [18.5, 20].
    ]
    clips = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% процентов в 2017 году",
        words=words,
        width=200, height=400, duration_s=20.0,
        callout_dur_s=0.6,
        skip_windows=[(18.5, 20.0)],
    )
    # Only the 87% at t=5 lands; the 2017 callout would clip into outro.
    assert len(clips) == 1
    assert clips[0].start < 6.0


def test_build_overlays_no_skip_windows_keeps_legacy_behaviour():
    """``skip_windows=None`` or empty must produce identical output
    to the pre-fix code path."""
    words = [
        _w("87%", 5.0),
        _w("процентов", 5.4),
    ]
    out = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% процентов",
        words=words,
        width=200, height=400, duration_s=20.0,
    )
    out_empty = nc.build_overlays(
        ImageClip=_StubClip,
        script="87% процентов",
        words=words,
        width=200, height=400, duration_s=20.0,
        skip_windows=[],
    )
    assert len(out) == len(out_empty) == 1
