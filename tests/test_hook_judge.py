"""Unit tests for core.hook_judge — pure logic only."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.hook_judge import MAX_HOOK_CHARS, extract_hook  # noqa: E402


def test_extract_hook_short_script():
    s = "Знали ли вы, что Python ускорился в 5 раз? Это правда!"
    h = extract_hook(s)
    # First 2 sentences.
    assert "Python ускорился в 5 раз" in h
    assert "Это правда" in h


def test_extract_hook_one_sentence():
    s = "Без знаков препинания это одна большая фраза без точек"
    h = extract_hook(s)
    assert h == s


def test_extract_hook_caps_length():
    s = ". ".join(["Очень длинное предложение которое не помещается в лимит"] * 20) + "."
    h = extract_hook(s)
    assert len(h) <= MAX_HOOK_CHARS + 3  # +3 for "..."
    assert h.endswith("...") or len(h) <= MAX_HOOK_CHARS


def test_extract_hook_empty():
    assert extract_hook("") == ""
    assert extract_hook(None) == ""


def test_extract_hook_strips_whitespace():
    h = extract_hook("   Hello world.   ")
    assert h.startswith("Hello")
