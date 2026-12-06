"""Tests for core.hindsight_hooks selection + dedup."""
import pytest

from core import hindsight_hooks


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(hindsight_hooks, "CACHE_PATH", tmp_path / "hh.yaml")
    yield


def test_hook_sentence_finds_first_terminal():
    s = hindsight_hooks._hook_sentence("Это шок-факт. Дальше не важно.")
    assert s.startswith("Это шок-факт")
    assert s.endswith(".")


def test_hook_sentence_falls_back_to_first_line():
    s = hindsight_hooks._hook_sentence("первая строка без точки\nвторая строка")
    assert s.startswith("первая строка")


def test_clean_strips_dates():
    out = hindsight_hooks._clean("Сегодня я расскажу про 2024 год")
    assert "Сегодня" not in out
    assert "2024" not in out


def test_dedup_removes_near_duplicates():
    picks = [
        {"hook": "Этот факт изменит твою жизнь", "score": 100},
        {"hook": "Этот факт изменит твою жизнь.", "score": 90},
        {"hook": "Совершенно другая идея с другим текстом", "score": 80},
    ]
    out = hindsight_hooks._dedup(picks, threshold=0.5)
    assert len(out) == 2


def test_prompt_fragment_when_disabled(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "HINDSIGHT_HOOKS_ENABLED", False)
    assert hindsight_hooks.prompt_fragment() == ""


def test_prompt_fragment_empty_when_no_picks(monkeypatch):
    monkeypatch.setattr(hindsight_hooks, "get", lambda *, top_k=None: [])
    assert hindsight_hooks.prompt_fragment() == ""


def test_prompt_fragment_includes_bullets(monkeypatch):
    monkeypatch.setattr(hindsight_hooks, "get", lambda *, top_k=None: [
        {"hook": "Hook one.", "retention": 70.0},
        {"hook": "Hook two.", "retention": 65.0},
    ])
    frag = hindsight_hooks.prompt_fragment()
    assert "Hook one." in frag
    assert "Hook two." in frag
    assert "ПРИМЕРЫ" in frag
