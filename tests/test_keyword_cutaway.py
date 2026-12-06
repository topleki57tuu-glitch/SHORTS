"""Tests for DE — keyword cutaway flash."""
from core import keyword_cutaway as kc


def test_is_cutaway_numbers():
    assert kc.is_cutaway_word("87%")
    assert kc.is_cutaway_word("100")
    assert kc.is_cutaway_word("2026")


def test_is_cutaway_proper_noun_mid_sentence():
    assert kc.is_cutaway_word("Python", is_first_in_sentence=False)
    assert kc.is_cutaway_word("OpenAI", is_first_in_sentence=False)


def test_proper_noun_at_sentence_start_skipped():
    """Capitalised words at sentence start are NOT proper nouns."""
    assert not kc.is_cutaway_word("Привет", is_first_in_sentence=True)


def test_lowercase_word_negative():
    assert not kc.is_cutaway_word("python")
    assert not kc.is_cutaway_word("ai")


def test_pick_respects_min_gap():
    words = [
        {"word": "Python", "start": 1.0, "end": 1.4},
        {"word": "Java", "start": 1.5, "end": 1.9},      # too close
        {"word": "100%", "start": 5.0, "end": 5.4},      # ok
        {"word": "GPT", "start": 9.0, "end": 9.4},       # ok
    ]
    out = kc.pick_cutaway_words(words, min_gap_s=2.5)
    assert len(out) == 3
    assert [w["word"] for w in out] == ["Python", "100%", "GPT"]


def test_pick_skips_starts_in_skip_set():
    words = [
        {"word": "Python", "start": 1.0, "end": 1.4},
        {"word": "100%", "start": 5.0, "end": 5.4},
    ]
    out = kc.pick_cutaway_words(
        words, min_gap_s=1.0, skip_starts={1.0},
    )
    assert [w["word"] for w in out] == ["100%"]


def test_pick_caps_max():
    words = [
        {"word": f"Word{i}", "start": i * 3.0, "end": i * 3.0 + 0.3}
        for i in range(20)
    ]
    out = kc.pick_cutaway_words(words, max_n=3)
    assert len(out) == 3


def test_render_cutaway_frame_returns_array():
    arr = kc.render_cutaway_frame(word="100%", width=1080, height=1920)
    assert arr.shape == (1920, 1080, 4)
