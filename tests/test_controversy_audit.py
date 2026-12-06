"""Unit tests for core.controversy_audit (CE)."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import controversy_audit as ca  # noqa: E402


def test_heuristic_flat_script_low_score():
    r = ca.heuristic_score("Сегодня говорим о Python. Это полезный язык.")
    assert r["score"] == 0
    assert not r["ok"]


def test_heuristic_absolutes_lift_score():
    r = ca.heuristic_score(
        "Все девы делают эту ошибку. Никто не говорит о ней. "
        "Всегда проверяй типы перед прод-релизом."
    )
    assert r["absolutes"] >= 3
    assert r["score"] >= 2
    assert r["ok"]


def test_heuristic_contrarian_phrase_counts():
    r = ca.heuristic_score("Книги по Python — это миф о пользе и теря время.")
    assert r["contrarian_hits"] >= 1
    assert r["score"] >= 1


def test_audit_heuristic_short_circuit():
    out = asyncio.run(ca.audit(
        "Все ошибаются насчёт этого.", use_llm=False,
    ))
    assert out["method"] == "heuristic"
    assert out["ok"]


def test_audit_llm_called_when_heuristic_low(monkeypatch):
    async def _fake_llm(_):
        return 2
    monkeypatch.setattr(ca, "llm_score", _fake_llm)
    out = asyncio.run(ca.audit("Тихий нейтральный текст.", use_llm=True))
    assert out["method"] == "llm"
    assert out["score"] == 2
    assert out["ok"]


def test_audit_llm_failure_falls_back(monkeypatch):
    async def _fake_llm(_):
        return -1
    monkeypatch.setattr(ca, "llm_score", _fake_llm)
    out = asyncio.run(ca.audit("Безобидный текст.", use_llm=True))
    assert out["method"] == "heuristic_fallback"
    assert not out["ok"]


def test_prompt_fragment_non_empty():
    assert "CONTROVERSY" in ca.prompt_fragment()
