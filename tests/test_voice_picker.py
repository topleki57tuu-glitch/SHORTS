"""Unit tests for core.voice_picker — genre-aware voice selection."""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import voice_picker  # noqa: E402
from core.voice_picker import pick_voice  # noqa: E402


def _seeded() -> random.Random:
    return random.Random(42)


def test_returns_fixed_when_rotation_off(monkeypatch):
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", False)
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE", "Kore")
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL", ["Puck", "Leda"])
    assert pick_voice(format_type="comedy") == "Kore"


def test_returns_fixed_when_pool_empty(monkeypatch):
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE", "Kore")
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL", [])
    assert pick_voice(format_type="comedy") == "Kore"


def test_educational_picks_calm_voice(monkeypatch):
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL",
                        ["Kore", "Charon", "Orus", "Puck", "Leda", "Aoede", "Zephyr"])
    # Run a bunch — every result must be a "calm" voice.
    calm = {"Kore", "Charon", "Orus"}
    rng = _seeded()
    for _ in range(20):
        v = pick_voice(format_type="educational", rng=rng)
        assert v in calm, f"educational pick {v!r} not calm"


def test_horror_picks_dramatic(monkeypatch):
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL",
                        ["Kore", "Charon", "Aoede", "Puck", "Leda"])
    dramatic = {"Charon", "Aoede"}
    rng = _seeded()
    for _ in range(20):
        v = pick_voice(format_type="horror", rng=rng)
        assert v in dramatic


def test_unknown_format_falls_back_to_pool(monkeypatch):
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    pool = ["Puck", "Leda", "Kore"]
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL", pool)
    v = pick_voice(format_type="alien_genre", rng=_seeded())
    assert v in pool


def test_format_overrides_hook(monkeypatch):
    """When both format and hook give tone hints, format wins."""
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL",
                        ["Kore", "Charon", "Aoede", "Puck", "Leda"])
    rng = _seeded()
    # format=horror -> dramatic, hook=story -> upbeat. Format must win.
    for _ in range(15):
        v = pick_voice(format_type="horror", hook_style="story", rng=rng)
        assert v in {"Charon", "Aoede"}


def test_only_pool_voices_returned(monkeypatch):
    """If a tone wants Charon but pool excludes it, fall back to pool."""
    monkeypatch.setattr(voice_picker.settings, "VOICE_ROTATE", True)
    pool = ["Puck", "Leda"]  # no calm voices
    monkeypatch.setattr(voice_picker.settings, "GEMINI_VOICE_POOL", pool)
    rng = _seeded()
    for _ in range(10):
        v = pick_voice(format_type="educational", rng=rng)
        assert v in pool
