"""Tests for story-arc probability-based prompt fragment."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import story_arc


def test_zero_probability_returns_empty(monkeypatch):
    monkeypatch.setattr(story_arc.settings, "STORY_ARC_PROBABILITY", 0.0)
    for _ in range(20):
        assert story_arc.maybe_prompt_fragment() == ""


def test_full_probability_always_returns_fragment(monkeypatch):
    monkeypatch.setattr(story_arc.settings, "STORY_ARC_PROBABILITY", 1.0)
    out = story_arc.maybe_prompt_fragment()
    assert out
    assert "STORY-ARC MODE" in out
    assert "ЗАВЯЗКА" in out
    assert "ПОВОРОТ" in out


def test_partial_probability_distribution(monkeypatch):
    """Over many trials, hit-rate should track the probability."""
    monkeypatch.setattr(story_arc.settings, "STORY_ARC_PROBABILITY", 0.5)
    n = 400
    hits = sum(1 for _ in range(n) if story_arc.maybe_prompt_fragment())
    # Allow generous slack for randomness; 0.5 should land between 0.35 and 0.65.
    assert 0.35 * n < hits < 0.65 * n


def test_negative_probability_treated_as_off(monkeypatch):
    monkeypatch.setattr(story_arc.settings, "STORY_ARC_PROBABILITY", -0.2)
    assert story_arc.maybe_prompt_fragment() == ""


def test_fragment_contains_explicit_anti_factlist_guidance(monkeypatch):
    monkeypatch.setattr(story_arc.settings, "STORY_ARC_PROBABILITY", 1.0)
    out = story_arc.maybe_prompt_fragment()
    assert "3 факта" in out  # we explicitly tell the LLM not to start that way
    assert "конкрет" in out.lower()
