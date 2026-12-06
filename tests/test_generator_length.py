"""Tests for the script-length window logic in core.generator.

Regression motivation: the original ``LANG_INSTRUCTIONS`` told the LLM
to produce ``30-60 seconds of speech``, and the model gravitated to the
long end every time — producing ~84-word scripts that took ~41s on the
Russian Gemini Kore voice. That's ~37% over the 30s Shorts retention
target. The instruction is now driven by ``VIDEO_TARGET_DURATION_S``
and a per-language WPM table.
"""

import pytest

from core import generator as g


def test_length_window_default_is_30s_target():
    min_s, max_s, min_w, max_w = g._length_window("ru")
    assert (min_s, max_s) == (25, 33), \
        "default target=30s should yield 25-33s window"
    # 25s × 120wpm × 0.9 / 60 = 45 words; 33s × 120wpm × 1.1 / 60 = 72.6 → 73
    assert min_w == 45
    assert max_w == 73


def test_length_window_scales_with_target(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "VIDEO_TARGET_DURATION_S", 45.0)
    min_s, max_s, min_w, max_w = g._length_window("ru")
    assert (min_s, max_s) == (40, 48)
    # Words scale proportionally.
    assert max_w > 90


def test_length_window_english_is_faster():
    """EN voices clock in faster than RU on the same providers."""
    _, _, _, ru_max = g._length_window("ru")
    _, _, _, en_max = g._length_window("en")
    assert en_max > ru_max, "EN word budget must exceed RU at same target"


def test_lang_instruction_contains_explicit_numbers():
    """The LLM compliance heuristic: hard numbers in the prompt land
    more reliably than vague qualitative cues. Both seconds AND words
    must appear so the model has two anchors to triangulate on."""
    ru = g.LANG_INSTRUCTIONS["ru"]
    assert "секунд" in ru
    assert "слов" in ru
    # Make sure the old "30-60 seconds" rubric didn't sneak back.
    assert "30-60" not in ru
    en = g.LANG_INSTRUCTIONS["en"]
    assert "seconds" in en
    assert "words" in en
    assert "30-60" not in en


def test_lang_instructions_proxy_reflects_runtime_setting(monkeypatch):
    """The LANG_INSTRUCTIONS module-level binding must be a live proxy
    so that test fixtures patching VIDEO_TARGET_DURATION_S see the
    updated window without re-importing the module."""
    from config import settings
    monkeypatch.setattr(settings, "VIDEO_TARGET_DURATION_S", 20.0)
    ru = g.LANG_INSTRUCTIONS["ru"]
    # 20s target → 15-23s window
    assert "15-23" in ru


def test_lang_instructions_get_falls_back():
    out = g.LANG_INSTRUCTIONS.get("xx", "fallback")
    # Unknown lang → uses generic WPM (130) and english phrasing.
    assert "Write ONLY in English" in out or out == "fallback"


def test_clamp_script_length_noop_when_within_budget():
    """At default target=30s the RU budget is up to 73 words. A 50-word
    script must pass through untouched."""
    script = " ".join(["слово"] * 50) + "."
    assert g.clamp_script_length(script, lang="ru") == script


def test_clamp_script_length_trims_at_sentence_boundary():
    """A 100-word script (well over 115% of the 73-word RU ceiling)
    should be cut at the LAST sentence that still fits the budget."""
    # 5 sentences × 30 words each = 150 words total.
    sent = " ".join(["x"] * 30) + "."
    script = " ".join([sent] * 5)
    out = g.clamp_script_length(script, lang="ru")
    # Output must be strictly shorter, end on a period (not mid-word),
    # and fit the 73-word RU budget plus the always-keep-first rule.
    assert out != script
    assert out.endswith(".")
    assert len(out.split()) <= 73


def test_clamp_script_length_keeps_first_sentence_if_alone_overruns():
    """Single oversize sentence — never produce empty output; the
    upstream judge has another shot at flagging it."""
    script = " ".join(["w"] * 200) + "."
    out = g.clamp_script_length(script, lang="ru")
    assert out.strip() == script.strip()


def test_clamp_script_length_handles_empty():
    assert g.clamp_script_length("") == ""
    assert g.clamp_script_length("   ") == "   "
