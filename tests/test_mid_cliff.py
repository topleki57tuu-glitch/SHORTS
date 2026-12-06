"""Unit tests for core.mid_cliff."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import mid_cliff  # noqa: E402


def test_split_beats_blank_line():
    s = "Beat 1.\n\nBeat 2.\n\nBeat 3.\n\nBeat 4."
    assert mid_cliff._split_beats(s) == ["Beat 1.", "Beat 2.", "Beat 3.", "Beat 4."]


def test_split_beats_sentence_fallback():
    s = "S1. S2. S3. S4. S5. S6. S7. S8."
    out = mid_cliff._split_beats(s)
    assert len(out) == 4  # quartile grouping


def test_has_existing_cliff_detects_known_cues():
    assert mid_cliff._has_existing_cliff("Но дальше — самое странное.")
    assert mid_cliff._has_existing_cliff("И вот что я понял")
    assert not mid_cliff._has_existing_cliff("Обычное продолжение текста")


@pytest.mark.asyncio
async def test_inject_returns_unchanged_on_short_script():
    out, phrase = await mid_cliff.inject("Только один бит без структуры.")
    assert out == "Только один бит без структуры."
    assert phrase == ""


@pytest.mark.asyncio
async def test_inject_uses_fallback_when_llm_empty(monkeypatch):
    async def _empty(_):
        return ""
    monkeypatch.setattr(mid_cliff, "_generate_cliff", _empty)
    s = "Бит 1.\n\nБит 2.\n\nБит 3.\n\nБит 4."
    out, phrase = await mid_cliff.inject(s, after_beat=2)
    assert phrase  # one of the fallbacks
    assert phrase in mid_cliff._FALLBACKS
    # Phrase ended up at the start of beat 3.
    blocks = out.split("\n\n")
    assert blocks[2].startswith(phrase)


@pytest.mark.asyncio
async def test_inject_uses_llm_phrase(monkeypatch):
    async def _stub(_):
        return "Сейчас будет интересно."
    monkeypatch.setattr(mid_cliff, "_generate_cliff", _stub)
    s = "Бит один.\n\nБит два.\n\nБит три.\n\nБит четыре."
    out, phrase = await mid_cliff.inject(s, after_beat=2)
    assert phrase == "Сейчас будет интересно."
    assert phrase in out
    # Original first beat untouched.
    assert out.startswith("Бит один.")


@pytest.mark.asyncio
async def test_inject_skips_when_next_beat_already_teased(monkeypatch):
    async def _stub(_):
        return "should not appear"
    monkeypatch.setattr(mid_cliff, "_generate_cliff", _stub)
    s = "Бит 1.\n\nБит 2.\n\nНо дальше — самое странное. Бит 3.\n\nБит 4."
    out, phrase = await mid_cliff.inject(s, after_beat=2)
    assert phrase == ""
    assert out == s


@pytest.mark.asyncio
async def test_generate_cliff_caps_word_count(monkeypatch):
    async def _verbose(prompt, system):
        return " ".join(["слово"] * 30)

    class _Stub:
        async def generate(self, prompt, system):
            return await _verbose(prompt, system)

    monkeypatch.setattr(mid_cliff, "llm_service", _Stub())
    out = await mid_cliff._generate_cliff("next beat content")
    assert out == ""  # rejected for being too long
