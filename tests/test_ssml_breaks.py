"""
Tests for SSML <break/> injection (ElevenLabs natural-pacing helper):

1. inject_breaks adds tags before reveal phrases ("решение", "трюк"),
   after questions, and around numbers / percentages.
2. Already-tagged text is left alone (idempotent).
3. ``_group_chars_to_words`` swallows leaked SSML chars from the
   alignment — protects karaoke from a bad SDK that surfaces tags
   verbatim.
"""
from __future__ import annotations

import pytest


def test_injects_break_before_reveal_phrase_ru():
    from core.ssml_breaks import inject_breaks

    out = inject_breaks("Используй enumerate. Это решение проще.", lang="ru")
    assert '<break time="' in out
    # The break must precede the reveal stem, not follow it.
    assert out.index("<break") < out.index("решение")


def test_injects_break_after_question_then_new_sentence():
    from core.ssml_breaks import inject_breaks

    out = inject_breaks("Знаешь почему? Потому что enumerate.", lang="ru")
    # Break must be between '?' and 'Потому'.
    q_idx = out.index("?")
    sent2_idx = out.index("Потому")
    assert q_idx < out.index("<break") < sent2_idx


def test_injects_break_around_percentage():
    from core.ssml_breaks import inject_breaks

    out = inject_breaks("Около 70% разработчиков делают это", lang="ru")
    assert "<break" in out
    # Percentage stays intact.
    assert "70%" in out


def test_idempotent_when_already_tagged():
    from core.ssml_breaks import inject_breaks

    pre = 'Решение <break time="500ms"/> простое.'
    assert inject_breaks(pre) == pre, "should not double-tag pre-tagged text"


def test_strip_ssml_removes_tags():
    from core.ssml_breaks import strip_ssml

    assert strip_ssml('hello <break time="500ms"/> world') == "hello  world"
    assert strip_ssml("plain text") == "plain text"


def test_word_grouper_swallows_ssml_chars():
    """If alignment leaks `<break time="500ms"/>` chars, they must NOT
    materialize as a 'break' word in the karaoke output."""
    from core.tts_service import _group_chars_to_words

    # Simulate "hi <break/> bye" with all chars in alignment.
    text = "hi <break/> bye"
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]
    words = _group_chars_to_words(chars, starts, ends, speed=1.0)
    assert [w["word"] for w in words] == ["hi", "bye"], (
        f"SSML chars should be filtered; got {words}"
    )


def test_word_grouper_drops_tag_tail_without_opening_bracket():
    """Real EL bug observed on video_97: alignment returns `... 25 0ms"/> ответ`
    where the leading `<break time="50` was swallowed by the model as an
    actual pause, leaving `0ms"/>` exposed. The grouper must drop it."""
    from core.tts_service import _group_chars_to_words

    text = 'hi 25 0ms"/> bye'
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]
    words = _group_chars_to_words(chars, starts, ends, speed=1.0)
    assert [w["word"] for w in words] == ["hi", "25", "bye"], (
        f"Tag tail `0ms\"/>` must be dropped; got {words}"
    )


def test_word_grouper_drops_phantom_digits_via_source_whitelist():
    """Real EL bug observed on video_100: ``<break time="250ms"/>`` is
    partially eaten — opening tag chars are absorbed as a real pause, the
    `0ms"/>` tail is caught by the regex sanitiser, but the leading ``25``
    survives because digits alone don't look like a tag fragment.

    Solution: when ``source_text`` (the original pre-SSML script) is
    provided, drop digit-only tokens that don't appear anywhere in it.
    """
    from core.tts_service import _group_chars_to_words

    text = "hi 25 bye"  # what EL's alignment leaked
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]

    # Original script has NO digits — "25" must be dropped as phantom.
    source = "Согласен или нет? Аргументируй в комментах."
    words = _group_chars_to_words(chars, starts, ends, speed=1.0, source_text=source)
    assert [w["word"] for w in words] == ["hi", "bye"], (
        f"Phantom digits absent from source must be dropped; got {words}"
    )


def test_word_grouper_keeps_digits_present_in_source():
    """Inverse: if the script legitimately contains "25" (e.g. "25% faster"),
    we must NOT drop it. The whitelist is keyed on actual source content."""
    from core.tts_service import _group_chars_to_words

    text = "speed 25 percent"
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]

    source = "Improves speed by 25 percent on average."
    words = _group_chars_to_words(chars, starts, ends, speed=1.0, source_text=source)
    assert [w["word"] for w in words] == ["speed", "25", "percent"], (
        f"Digits present in source must be kept; got {words}"
    )


def test_word_grouper_does_not_drop_alphabetic_words_via_whitelist():
    """The whitelist must ONLY filter digit-only tokens — never real words.

    EL sometimes returns minor re-tokenisations of legitimate text, and a
    'word must be in source' check on every token would false-positive on
    those. Keep the safety rail to digits only.
    """
    from core.tts_service import _group_chars_to_words

    text = "hello world"
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]

    # Source mentions neither word, but they're alphabetic so must be kept.
    source = "completely unrelated script content here"
    words = _group_chars_to_words(chars, starts, ends, speed=1.0, source_text=source)
    assert [w["word"] for w in words] == ["hello", "world"]


def test_word_grouper_drops_orphan_quoted_tag_attribute():
    """Another shape of leak: a quoted attribute fragment like `500ms"`
    surviving alone — must also be filtered."""
    from core.tts_service import _group_chars_to_words

    text = 'a 500ms" b'
    chars = list(text)
    starts = [i * 0.1 for i in range(len(chars))]
    ends   = [(i + 1) * 0.1 for i in range(len(chars))]
    words = _group_chars_to_words(chars, starts, ends, speed=1.0)
    assert [w["word"] for w in words] == ["a", "b"], (
        f"Quoted-attribute fragment must be dropped; got {words}"
    )
