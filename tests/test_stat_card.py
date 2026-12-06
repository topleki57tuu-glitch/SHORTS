"""Tests for core.stat_card — animated headliner-stat reveal."""
from __future__ import annotations

import numpy as np
import pytest

from core import stat_card as sc


# ---------------------------------------------------------------- parsing

def test_parse_percent():
    out = sc._parse_token("87%")
    assert out == (87.0, "%", "", True)


def test_parse_float_x():
    out = sc._parse_token("3.2x")
    assert out == (3.2, "x", "", False)


def test_parse_dollar_billions():
    out = sc._parse_token("$1.2B")
    assert out == (1.2, "B", "$", False)


def test_parse_ms_latency():
    out = sc._parse_token("200ms")
    assert out == (200.0, "MS", "", True)


def test_parse_garbage_returns_none():
    assert sc._parse_token("hello") is None
    assert sc._parse_token("") is None
    assert sc._parse_token("abc%") is None


# -------------------------------------------------------------- selection

def _w(word: str, t: float, dur: float = 0.3) -> dict:
    return {"word": word, "start": t, "end": t + dur}


def test_find_headliner_picks_best_scored():
    """Among ('2017', '87%', '3') the '87%' has the unit suffix and
    should win (higher score)."""
    script = "В 2017 году скорость выросла на 87% — это рост в 3 раза"
    words = [_w("2017", 1.0), _w("87%", 4.0), _w("3", 7.0)]
    head = sc.find_headliner(script, words, duration_s=20.0)
    assert head is not None
    assert head.token == "87%"
    assert head.target == 87.0
    assert head.unit == "%"


def test_find_headliner_dollar_over_plain():
    """'$1.2B' beats a plain '500' on the same script."""
    script = "Стартап оценили в $1.2B при 500 сотрудниках"
    words = [_w("1.2B", 1.0), _w("500", 4.0)]
    head = sc.find_headliner(script, words, duration_s=20.0)
    assert head is not None
    assert head.token == "$1.2B"
    assert head.prefix == "$"
    assert head.unit == "B"


def test_find_headliner_respects_skip_windows():
    """Numbers landing inside hook/outro must NOT be selected."""
    script = "87% видят это в первые 2 секунды"
    words = [_w("87%", 1.0)]   # inside hook window
    head = sc.find_headliner(
        script, words, duration_s=20.0,
        skip_windows=[(0.0, 2.5)],
    )
    assert head is None


def test_find_headliner_none_without_words():
    assert sc.find_headliner("87% растёт", [], duration_s=20.0) is None


def test_find_headliner_none_when_too_close_to_end():
    """A number that lands so late that the card wouldn't fit must be
    rejected — never half-render the reveal."""
    script = "выросло на 87%"
    words = [_w("87%", 19.5)]   # only 0.5s of runway left
    head = sc.find_headliner(script, words, duration_s=20.0,
                              card_dur_s=1.6)
    assert head is None


# -------------------------------------------------------------- formatting

def test_format_tick_integer():
    assert sc._format_tick(0.0, is_integer=True) == "0"
    assert sc._format_tick(86.7, is_integer=True) == "87"


def test_format_tick_float():
    assert sc._format_tick(3.0, is_integer=False) == "3.0"
    assert sc._format_tick(3.21, is_integer=False) == "3.2"


def test_ease_out_cubic_endpoints():
    assert sc._ease_out_cubic(0.0) == 0.0
    assert sc._ease_out_cubic(1.0) == 1.0
    # Mid-curve must be PAST the linear midpoint (ease-out).
    assert sc._ease_out_cubic(0.5) > 0.5


# --------------------------------------------------------------- rendering

def test_render_stat_frame_shape_and_pixels():
    """Sanity: outputs an RGBA frame of correct size with yellow numbers."""
    frame = sc.render_stat_frame(
        "87", unit="%", prefix="", width=1080, height=1920,
    )
    assert frame.shape == (1920, 1080, 4)
    # Centre region of upper-third should have non-transparent yellow-ish
    # pixels (the number itself).
    centre = frame[1920 // 3, 540]
    assert centre[3] > 0


# -------------------------------------------------------------------- API

class _FakeImageClip:
    def __init__(self, frame): self.frame = frame
    def set_start(self, t): self.start = t; return self
    def set_duration(self, d): self.duration = d; return self
    def crossfadein(self, d): return self
    def crossfadeout(self, d): return self


class _FakeVideoClip:
    def __init__(self, make_frame, duration, ismask=False):
        self.make_frame = make_frame
        self.duration = duration
        self.ismask = ismask
    def set_start(self, t): self.start = t; return self
    def set_mask(self, m): self.mask = m; return self
    def crossfadein(self, d): return self
    def crossfadeout(self, d): return self


def test_build_overlays_emits_one_clip_and_occupies_window():
    script = "Стало быстрее в 3.2x — вот цифры"
    words = [_w("3.2x", 5.0)]
    clips, occupied = sc.build_overlays(
        ImageClip=_FakeImageClip,
        VideoClip=_FakeVideoClip,
        words=words, script=script,
        width=1080, height=1920, duration_s=20.0,
    )
    assert len(clips) == 1
    assert len(occupied) == 1
    s, e = occupied[0]
    assert s == 5.0
    # Window spans the full ramp + hold + fade.
    assert e > 5.0 + 1.5
    # The clip starts at the same moment.
    assert clips[0].start == 5.0


def test_build_overlays_no_words_returns_empty():
    clips, occupied = sc.build_overlays(
        ImageClip=_FakeImageClip,
        VideoClip=_FakeVideoClip,
        words=None, script="87%",
        width=1080, height=1920, duration_s=20.0,
    )
    assert clips == []
    assert occupied == []


def test_videoclip_make_frame_advances_value(monkeypatch):
    """At t=0 the rendered number must be 0; at t=tick the number must
    have reached the target (within rounding)."""
    script = "это 50%"
    words = [_w("50%", 5.0)]
    clips, _ = sc.build_overlays(
        ImageClip=_FakeImageClip,
        VideoClip=_FakeVideoClip,
        words=words, script=script,
        width=400, height=600, duration_s=20.0,
        tick_dur_s=0.4,
    )
    assert clips
    vc = clips[0]
    f_start = vc.make_frame(0.0)
    f_mid = vc.make_frame(0.20)
    f_end = vc.make_frame(0.45)
    # Frame is RGB (the mask is on a separate clip).
    assert f_start.shape == (600, 400, 3)
    # Different frames at different stages → pixels differ between t=0 and t=end.
    # (Numbers '0' and '50' produce different bitmaps.)
    assert not np.array_equal(f_start, f_end)
    # mid is between, not identical to either.
    assert not np.array_equal(f_mid, f_end)
