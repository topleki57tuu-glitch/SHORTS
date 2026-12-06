"""Tests for core.question_sting — animated '?' on question sentences."""
from __future__ import annotations

import numpy as np

from core import question_sting as qs


# ---------------------------------------------------------------- detection

def test_find_question_endings_picks_last_word_per_sentence():
    script = "Что это значит? И почему важно? Не вопрос."
    out = qs.find_question_endings(script)
    assert out == ["значит", "важно"]


def test_find_question_endings_no_questions():
    assert qs.find_question_endings("Просто рассказ. Без вопросов.") == []
    assert qs.find_question_endings("") == []


def test_find_question_endings_multi_question_marks():
    """'???' should be treated as a single question terminator."""
    out = qs.find_question_endings("Серьёзно???")
    assert out == ["Серьёзно"]


def test_find_question_endings_handles_punctuation_in_word():
    """Apostrophes / hyphens stay in the captured token."""
    out = qs.find_question_endings("What's that? Is it 'real'?")
    assert out == ["that", "real"]


# ----------------------------------------------------------- word matching

def _w(word: str, t: float, dur: float = 0.3) -> dict:
    return {"word": word, "start": t, "end": t + dur}


def test_match_words_to_questions_basic():
    last = ["значит", "важно"]
    words = [
        _w("Что", 0.5), _w("это", 0.9), _w("значит", 1.4),
        _w("и", 3.0), _w("почему", 3.4), _w("важно", 4.0),
    ]
    times = qs.match_words_to_questions(last, words)
    assert times == [1.4, 4.0]


def test_match_words_to_questions_does_not_double_consume():
    """Two identical end-words must map to TWO different timestamps."""
    last = ["важно", "важно"]
    words = [
        _w("это", 0.5), _w("важно", 1.0),
        _w("ещё", 4.0), _w("важно", 4.5),
    ]
    times = qs.match_words_to_questions(last, words)
    assert times == [1.0, 4.5]


def test_match_words_to_questions_prefix_morphology():
    """Russian inflection: word in script ('значит') should match the
    Whisper word ('значите') by prefix lookup."""
    last = ["значит"]
    words = [_w("значите", 1.4)]
    times = qs.match_words_to_questions(last, words)
    assert times == [1.4]


# ---------------------------------------------------------------- rendering

def test_render_sting_frame_shape_and_yellow_pixels():
    frame = qs.render_sting_frame(width=1080, height=1920)
    assert frame.shape == (1920, 1080, 4)
    # The '?' lives in the upper-third — expect at least some
    # near-yellow opaque pixels in that band.
    band = frame[int(1920 * 0.20):int(1920 * 0.45), :, :]
    yellow_mask = (band[..., 0] > 200) & (band[..., 1] > 180) & (band[..., 2] < 80) & (band[..., 3] > 200)
    assert yellow_mask.sum() > 100   # plenty of yellow pixels in the mark


# ------------------------------------------------------------------ public

class _FakeImageClip:
    def __init__(self, frame): self.frame = frame
    def set_start(self, t): self.start = t; return self
    def set_duration(self, d): self.duration = d; return self
    def crossfadein(self, d): return self
    def crossfadeout(self, d): return self
    def fx(self, *a, **kw): return self


def test_build_overlays_emits_clips_for_questions():
    script = "Что это значит? Зачем оно нужно?"
    words = [
        _w("Что", 0.5), _w("это", 1.0), _w("значит", 1.5),
        _w("Зачем", 4.5), _w("оно", 4.9), _w("нужно", 5.4),
    ]
    clips = qs.build_overlays(
        ImageClip=_FakeImageClip,
        script=script, words=words,
        width=1080, height=1920, duration_s=20.0,
    )
    assert len(clips) == 2
    starts = sorted(c.start for c in clips)
    assert starts == [1.5, 5.4]


def test_build_overlays_caps_at_max_per_video():
    script = "А? Б? В? Г? Д?"
    words = [
        _w("А", 1.0), _w("Б", 4.0), _w("В", 7.0),
        _w("Г", 10.0), _w("Д", 13.0),
    ]
    clips = qs.build_overlays(
        ImageClip=_FakeImageClip,
        script=script, words=words,
        width=1080, height=1920, duration_s=20.0,
        max_per_video=2,
    )
    assert len(clips) == 2


def test_build_overlays_respects_skip_windows():
    """Question that lands inside the hook window (0..2.5) gets dropped."""
    script = "Зачем?"
    words = [_w("Зачем", 1.0)]
    clips = qs.build_overlays(
        ImageClip=_FakeImageClip,
        script=script, words=words,
        width=1080, height=1920, duration_s=20.0,
        skip_windows=[(0.0, 2.5)],
    )
    assert clips == []


def test_build_overlays_no_questions_returns_empty():
    clips = qs.build_overlays(
        ImageClip=_FakeImageClip,
        script="Просто текст без вопросов.",
        words=[_w("Просто", 1.0)],
        width=1080, height=1920, duration_s=20.0,
    )
    assert clips == []


def test_build_overlays_min_gap_enforced():
    """Two questions 1.5s apart with min_gap=3 → only one survives."""
    script = "Что это? Почему?"
    words = [_w("это", 4.0), _w("Почему", 5.5)]
    clips = qs.build_overlays(
        ImageClip=_FakeImageClip,
        script=script, words=words,
        width=1080, height=1920, duration_s=20.0,
        min_gap_s=3.0,
    )
    assert len(clips) == 1
