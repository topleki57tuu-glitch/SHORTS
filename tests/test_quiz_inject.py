"""Regression tests for ``core.quiz_inject``.

Pinning down two contracts that easily drift apart:

  1. The directive's example block must round-trip through
     ``core.quiz_card.extract_quiz`` (same regex source-of-truth).
  2. ``maybe_prompt_fragment`` honours the settings flags + probability
     gate so we don't accidentally inject 100% of the time.
"""
from __future__ import annotations

import re
from unittest.mock import patch

import pytest


# ─── has_quiz / extract round-trip ──────────────────────────────────────────

@pytest.mark.parametrize("script,expected", [
    # Russian Угадай with `?`
    ("Угадай: что быстрее?\nA. QuickSort\nB. BubbleSort", True),
    # Russian Вопрос with `:` separators
    ("Вопрос: какой год запуска ChatGPT?\nA. 2021\nB. 2022", True),
    # English Quiz
    ("Quiz: which one is faster?\nA. QuickSort\nB. BubbleSort", True),
    # Negative — no trigger word
    ("Какой алгоритм быстрее? Возможно, QuickSort. Возможно, BubbleSort.", False),
    # Negative — trigger word but no A/B options
    ("Угадай, какой алгоритм быстрее? Просто QuickSort.", False),
    # Negative — empty
    ("", False),
])
def test_has_quiz(script, expected):
    from core.quiz_inject import has_quiz
    assert has_quiz(script) is expected


def test_directive_example_blocks_are_parseable_by_quiz_card():
    """The few-shot examples we feed the LLM must parse with the
    ACTUAL extractor, otherwise the LLM would copy a useless template
    and the overlay would silently skip."""
    from core import quiz_inject
    from core.quiz_card import extract_quiz

    for fragment in (quiz_inject._FRAGMENT_RU, quiz_inject._FRAGMENT_EN):
        # Pull example blocks marked by trigger lines + A./B. lines.
        # We don't try to be clever — just make sure extract_quiz
        # returns SOMETHING for the fragment as a whole (it will pick
        # up the first parseable block, which is enough).
        out = extract_quiz(fragment)
        assert out is not None, (
            f"extract_quiz failed on directive fragment:\n{fragment!r}"
        )
        assert out["a"], "option A came back empty"
        assert out["b"], "option B came back empty"


# ─── probability gating ──────────────────────────────────────────────────────

def test_maybe_prompt_fragment_returns_empty_when_disabled():
    from core import quiz_inject
    with patch.object(quiz_inject.settings, "QUIZ_CARDS_ENABLED", False):
        assert quiz_inject.maybe_prompt_fragment() == ""


def test_maybe_prompt_fragment_returns_empty_when_inject_off():
    from core import quiz_inject
    with patch.object(quiz_inject.settings, "QUIZ_CARDS_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_ENABLED", False):
        assert quiz_inject.maybe_prompt_fragment() == ""


def test_maybe_prompt_fragment_always_when_p_is_one():
    """Probability 1.0 must inject every call; 0.0 must inject never."""
    from core import quiz_inject
    with patch.object(quiz_inject.settings, "QUIZ_CARDS_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_PROBABILITY", 1.0), \
         patch.object(quiz_inject.settings, "CONTENT_LANGUAGE", "ru"):
        for _ in range(10):
            assert quiz_inject.maybe_prompt_fragment() != ""


def test_maybe_prompt_fragment_never_when_p_is_zero():
    from core import quiz_inject
    with patch.object(quiz_inject.settings, "QUIZ_CARDS_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_PROBABILITY", 0.0):
        for _ in range(10):
            assert quiz_inject.maybe_prompt_fragment() == ""


def test_maybe_prompt_fragment_uses_lang_arg():
    """Explicit lang= overrides settings.CONTENT_LANGUAGE."""
    from core import quiz_inject
    with patch.object(quiz_inject.settings, "QUIZ_CARDS_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_ENABLED", True), \
         patch.object(quiz_inject.settings, "QUIZ_INJECT_PROBABILITY", 1.0):
        ru = quiz_inject.maybe_prompt_fragment(lang="ru")
        en = quiz_inject.maybe_prompt_fragment(lang="en")
        # Russian fragment contains a Cyrillic trigger token; English doesn't.
        assert "Угадай" in ru
        assert "Quiz:" in en
        assert ru != en


# ─── validate / log_validation ──────────────────────────────────────────────

def test_validate_round_trip():
    from core.quiz_inject import validate
    good = "Угадай: что быстрее?\nA. QuickSort\nB. BubbleSort"
    bad = "Это просто текст без квиза."
    assert validate(good)["ok"] is True
    assert validate(good)["found"] is True
    assert validate(bad)["ok"] is False
    assert validate(bad)["found"] is False
