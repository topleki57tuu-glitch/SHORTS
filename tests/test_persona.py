"""Tests for the channel persona layer."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import persona


@pytest.fixture
def isolated_persona(tmp_path, monkeypatch):
    monkeypatch.setattr(persona, "PERSONA_PATH", tmp_path / "persona.yaml")
    return tmp_path


def test_load_persona_writes_default_when_missing(isolated_persona):
    p = persona.load_persona()
    assert p["enabled"] is True
    assert "voice_traits" in p
    # Default file got written.
    assert persona.PERSONA_PATH.exists()


def test_load_persona_merges_partial_user_file(isolated_persona):
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text(
        "name: Test\nvoice_traits: [только мои]\n", encoding="utf-8"
    )
    p = persona.load_persona()
    assert p["name"] == "Test"
    assert p["voice_traits"] == ["только мои"]
    # Banned phrases come from defaults since user didn't override.
    assert "Поехали!" in p.get("banned_phrases", [])


def test_prompt_fragment_disabled_returns_empty(isolated_persona, monkeypatch):
    monkeypatch.setattr(persona.settings, "PERSONA_ENABLED", False)
    assert persona.prompt_fragment() == ""


def test_prompt_fragment_disabled_via_yaml(isolated_persona, monkeypatch):
    monkeypatch.setattr(persona.settings, "PERSONA_ENABLED", True)
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text("enabled: false\n", encoding="utf-8")
    assert persona.prompt_fragment() == ""


def test_prompt_fragment_includes_traits_and_phrases(isolated_persona, monkeypatch):
    monkeypatch.setattr(persona.settings, "PERSONA_ENABLED", True)
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text(
        "enabled: true\n"
        "name: Армен\n"
        "voice_traits:\n  - честный\n  - короткий\n"
        "opener_phrases: [\"Слушайте,\", \"Окей:\"]\n"
        "banned_phrases: [\"Поехали!\", \"В этом видео\"]\n"
        "signature_opinions: [\"Cursor лучше Copilot\"]\n",
        encoding="utf-8",
    )
    out = persona.prompt_fragment()
    assert "PERSONA" in out
    assert "Армен" in out
    assert "честный" in out
    assert "Слушайте," in out
    assert "Поехали!" in out
    assert "Cursor" in out


def test_validate_detects_banned_phrase(isolated_persona):
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text(
        "enabled: true\n"
        "banned_phrases:\n  - Поехали!\n  - сегодня поговорим\n",
        encoding="utf-8",
    )
    warns = persona.validate_script("Привет всем! Поехали! Сегодня покажу...")
    assert any("Поехали" in w for w in warns)


def test_validate_returns_empty_for_clean_script(isolated_persona):
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text(
        "enabled: true\nbanned_phrases:\n  - Поехали!\n",
        encoding="utf-8",
    )
    assert persona.validate_script("Слушайте, тут есть один нюанс.") == []


def test_validate_no_persona_no_warns(isolated_persona):
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text("enabled: false\n", encoding="utf-8")
    assert persona.validate_script("Привет, друзья! Поехали!") == []


def test_validate_case_insensitive(isolated_persona):
    persona.PERSONA_PATH.parent.mkdir(parents=True, exist_ok=True)
    persona.PERSONA_PATH.write_text(
        "enabled: true\nbanned_phrases:\n  - Поехали\n",
        encoding="utf-8",
    )
    warns = persona.validate_script("ПОЕХАЛИ ребята!")
    assert warns
