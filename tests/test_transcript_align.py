"""Tests for core.transcript_align — Whisper output → script aligner.

Motivation: production audit of video_67 surfaced these visible
karaoke artefacts (Whisper mishearing TTS speech):
  - ``ОБЛИЧНЫЕ``    → script said ``ОБЛАЧНЫЕ``
  - ``СЛЕДАЛАНИЕ`` → script said ``ИССЛЕДОВАНИЕ``
  - ``ПОКАЗАТЕЛЕТ`` → script said ``ПОКАЗАЛИ``

These tests pin the snapping behaviour against those exact inputs so
the bug can't silently regress.
"""

import pytest

from core import transcript_align as ta


def _mk(words: list[str]) -> list[dict]:
    """Quick helper: build a Whisper-shaped word list with monotonic
    timings (we don't care about exact values in these tests)."""
    return [
        {"word": w, "start": float(i), "end": float(i) + 0.5}
        for i, w in enumerate(words)
    ]


def test_align_noop_on_empty_inputs():
    assert ta.align_words(None, "anything") == []
    assert ta.align_words([], "anything") == []
    assert ta.align_words(_mk(["hi"]), "") == _mk(["hi"])
    assert ta.align_words(_mk(["hi"]), "   ") == _mk(["hi"])


def test_align_passes_through_perfect_match():
    """When Whisper output matches the script verbatim, no changes."""
    script = "облачные модели быстрее"
    whisper = _mk(["облачные", "модели", "быстрее"])
    out = ta.align_words(whisper, script)
    assert [w["word"] for w in out] == ["облачные", "модели", "быстрее"]


def test_align_fixes_oblichnye_to_oblachnye():
    """The flagship regression case: Whisper hears ``ОБЛИЧНЫЕ`` for a
    script that clearly says ``облачные``."""
    script = "облачные LLM могут быть значительно быстрее"
    whisper = _mk(["ОБЛИЧНЫЕ", "LLM", "могут", "быть"])
    out = ta.align_words(whisper, script)
    # First word should snap to the script's "облачные".
    assert out[0]["word"] == "облачные"
    # Untouched words remain.
    assert out[1]["word"] == "LLM"
    assert out[2]["word"] == "могут"


def test_align_fixes_pokazatelet_to_pokazali():
    """Whisper mishears ``показали`` as ``ПОКАЗАТЕЛЕТ`` — long edit
    distance but still over the similarity floor."""
    script = "исследования показали что облачные решения"
    whisper = _mk(["исследования", "ПОКАЗАТЕЛЕТ", "что", "облачные"])
    out = ta.align_words(whisper, script)
    assert out[1]["word"] == "показали"


def test_align_preserves_timing_fields():
    """Snapping must NEVER mutate start/end — those are used for
    karaoke timing and overlay sync."""
    script = "облачные модели"
    whisper = [
        {"word": "ОБЛИЧНЫЕ", "start": 1.23, "end": 1.78},
        {"word": "модели", "start": 1.85, "end": 2.30},
    ]
    out = ta.align_words(whisper, script)
    assert out[0]["start"] == 1.23
    assert out[0]["end"] == 1.78
    assert out[1]["start"] == 1.85
    assert out[1]["end"] == 2.30


def test_align_does_not_mutate_input():
    """Caller may still hold a reference to the original list; we must
    never mutate it in-place."""
    script = "облачные модели"
    whisper = _mk(["ОБЛИЧНЫЕ", "модели"])
    snapshot = [dict(w) for w in whisper]
    ta.align_words(whisper, script)
    assert whisper == snapshot


def test_align_preserves_trailing_punctuation():
    """If Whisper emitted ``ОБЛИЧНЫЕ,`` (with a comma) the snapped form
    should be ``облачные,`` — not stripped — so SRT and chunk-subtitle
    flows keep their sentence boundaries intact."""
    script = "облачные модели быстрее"
    whisper = _mk(["ОБЛИЧНЫЕ,"])
    out = ta.align_words(whisper, script)
    assert out[0]["word"] == "облачные,"


def test_align_does_not_snap_unrelated_words():
    """Below the similarity floor: word in script doesn't even
    resemble Whisper output → no change. Prevents random misfires."""
    script = "кот сидит на дереве"
    whisper = _mk(["пёс", "лает"])
    out = ta.align_words(whisper, script)
    # No swap: Whisper words have <0.62 similarity with any script token.
    assert out[0]["word"] == "пёс"
    assert out[1]["word"] == "лает"


def test_align_advances_anchor_after_match():
    """A word at position N in Whisper should snap to a token near
    position N in the script — not jump to a far-away duplicate."""
    # The word "модели" appears twice; the first Whisper word should
    # snap to the FIRST occurrence so anchoring stays in sync.
    script = "облачные модели быстрее но локальные модели приватнее"
    whisper = _mk(["ОБЛИЧНЫЕ", "МАДЕЛИ", "БЫСТРИЕ"])
    out = ta.align_words(whisper, script)
    assert out[0]["word"] == "облачные"
    assert out[1]["word"] == "модели"  # the *first* one
    assert out[2]["word"] == "быстрее"


def test_align_handles_uppercase_script_match_case_insensitively():
    """The script may be all-caps in a hook beat. Comparison must
    still find the match; substitution uses the original-script case."""
    script = "ОБЛАЧНЫЕ модели работают"
    whisper = _mk(["обличные", "модели"])
    out = ta.align_words(whisper, script)
    assert out[0]["word"] == "ОБЛАЧНЫЕ"  # script casing preserved


def test_align_skips_malformed_word_entry():
    """A non-dict entry sneaking in shouldn't crash the aligner."""
    bad = [{"word": "облачные", "start": 0.0, "end": 0.5}, "not-a-dict"]
    out = ta.align_words(bad, "облачные модели")
    assert out[0]["word"] == "облачные"
    assert out[1] == "not-a-dict"


def test_similarity_helper_values():
    """Spot-check the helper so the calibration constant in
    transcript_align stays defensible."""
    assert ta._similarity("облачные", "обличные") > 0.85
    assert ta._similarity("показали", "показателет") > 0.55
    assert ta._similarity("кот", "пёс") == 0.0
    assert ta._similarity("", "") == 0.0
    assert ta._similarity("abc", "abc") == 1.0
