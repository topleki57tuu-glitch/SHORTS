"""Unit tests for core.scene_align."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.scene_align import align_beats, split_beats  # noqa: E402


def test_split_beats_blank_line_separated():
    script = "Hook line.\n\nBody beat 1.\n\nBody beat 2.\n\nClosing."
    beats = split_beats(script, target_n=6)
    assert len(beats) == 4
    assert beats[0] == "Hook line."


def test_split_beats_falls_back_to_sentences():
    script = "First. Second. Third. Fourth. Fifth. Sixth."
    beats = split_beats(script, target_n=6)
    assert len(beats) == 6


def test_split_beats_groups_excess_sentences():
    sentences = " ".join(f"Sentence{i}." for i in range(12))
    beats = split_beats(sentences, target_n=4)
    assert len(beats) == 4


def test_split_beats_empty():
    assert split_beats("") == []


def test_split_beats_strips_stage_directions():
    script = "[INTRO] Hook.\n\n[BODY] Beat."
    beats = split_beats(script, target_n=6)
    # Stage directions stripped, blank-line separation preserved.
    assert "INTRO" not in beats[0]
    assert "BODY" not in beats[1]


def test_align_beats_equal_split_when_no_words():
    beats = ["one", "two", "three"]
    ranges = align_beats(beats, [], audio_duration=30.0)
    assert len(ranges) == 3
    # Equal slicing.
    assert ranges[0][0] == 0.0
    assert ranges[-1][1] == 30.0


def test_align_beats_uses_word_timestamps():
    beats = ["First beat", "Second beat", "Third beat"]
    words = [
        {"word": "First", "start": 0.0},
        {"word": "beat", "start": 0.5},
        {"word": "Second", "start": 5.0},
        {"word": "beat", "start": 5.5},
        {"word": "Third", "start": 12.0},
        {"word": "beat", "start": 12.5},
    ]
    ranges = align_beats(beats, words, audio_duration=15.0)
    assert len(ranges) == 3
    # First beat should start near 0.
    assert ranges[0][0] < 1.0
    # Second beat should start near 5s.
    assert 4.0 < ranges[1][0] < 6.0
    # Last beat ends at audio_duration.
    assert ranges[-1][1] == 15.0


def test_align_beats_monotonic():
    """Output ranges must be non-overlapping & sorted."""
    beats = ["a", "b", "c"]
    words = [
        {"word": "a", "start": 0.0},
        {"word": "b", "start": 3.0},
        {"word": "c", "start": 6.0},
    ]
    ranges = align_beats(beats, words, audio_duration=10.0)
    starts = [s for s, _e in ranges]
    assert starts == sorted(starts)
    for i in range(len(ranges) - 1):
        assert ranges[i][1] <= ranges[i + 1][0] + 0.01


def test_align_beats_no_word_match_falls_back():
    """When no beat words match the transcript, alignment must not crash."""
    beats = ["zzz", "yyy", "xxx"]  # nothing matches the transcript
    words = [
        {"word": "alpha", "start": 0.0},
        {"word": "beta", "start": 5.0},
        {"word": "gamma", "start": 10.0},
    ]
    ranges = align_beats(beats, words, audio_duration=15.0)
    assert len(ranges) == 3
    # Last range must end at audio_duration.
    assert ranges[-1][1] == 15.0
    # No range should be empty/negative.
    for s, e in ranges:
        assert e > s
