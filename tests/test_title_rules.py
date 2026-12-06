"""Unit tests for core.title_rules."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import title_rules as tr


def test_filter_banned_patterns():
    # Bad starts
    assert not tr.filter_banned_patterns("Узнай, как оптимизировать SQL!")
    assert not tr.filter_banned_patterns("Узнайте секрет Python")
    assert not tr.filter_banned_patterns("Вы не поверите, как это работает")
    assert not tr.filter_banned_patterns("Прямо сейчас переходи на Cursor")
    assert not tr.filter_banned_patterns("Невероятно! Новый Claude 4.5 вышел")
    assert not tr.filter_banned_patterns("Вот как надо писать декораторы")

    # Clean titles
    assert tr.filter_banned_patterns("Как оптимизировать SQL за 5 минут")
    assert tr.filter_banned_patterns("Этот трюк в Python сэкономит вам часы")


def test_count_emojis():
    assert tr.count_emojis("Простой заголовок") == 0
    assert tr.count_emojis("Заголовок с эмодзи 🚀") == 1
    assert tr.count_emojis("Слишком много эмодзи 😱🔥⚡") == 3


def test_strip_excess_emojis():
    assert tr.strip_excess_emojis("Простой заголовок", max_emojis=1) == "Простой заголовок"
    assert tr.strip_excess_emojis("Заголовок с эмодзи 🚀", max_emojis=1) == "Заголовок с эмодзи 🚀"
    # Note: Emoji characters in Python strings are matched by character regex, so let's verify stripping
    # If there are multiple emojis, it keeps the first N.
    stripped = tr.strip_excess_emojis("😱 Заголовок 🔥 с эмодзи ⚡", max_emojis=1)
    # The first emoji is 😱, others should be stripped
    assert "😱" in stripped
    assert "🔥" not in stripped
    assert "⚡" not in stripped


def test_has_tech_mention():
    assert tr.has_tech_mention("Как ускорить Python в 10 раз")
    assert tr.has_tech_mention("Почему Claude лучше GPT")
    assert not tr.has_tech_mention("Почему этот код работает медленно")


def test_score_title():
    # Baseline title vs optimized title
    bad = "Узнай, как делать промпты прямо сейчас 😱🔥⚡"  # banned starter (-25), weak pattern (-20), excess emojis (-20)
    good = "3 промпта для Claude, которые ускорят работу в 2 раза 🚀"  # number (+10), tech (+12), 1 emoji (0)

    score_bad = tr.score_title(bad)
    score_good = tr.score_title(good)

    assert score_good > score_bad
    assert score_good > 50.0  # Should be boosted
    assert score_bad < 40.0  # Should be heavily penalized


def test_pick_best():
    candidates = [
        "Узнай, как ускорить Python",  # Bad (banned starter)
        "Как ускорить Python",  # Neutral
        "3 трюка, которые ускорят Python в 10 раз за 5 минут 🚀"  # Very good
    ]
    best_idx = tr.pick_best(candidates)
    assert best_idx == 2
