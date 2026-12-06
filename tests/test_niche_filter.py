"""Unit tests for core.niche_filter — niche gating of topic candidates."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import niche_filter  # noqa: E402


def test_no_keywords_passes_everything(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "")
    assert niche_filter.matches_niche("any topic at all") is True
    assert niche_filter.gate("anything", source="test") is True


def test_keyword_match_passes(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "ai,python,программ")
    assert niche_filter.gate("Какие фишки Python 3.13 ускоряют код", source="t") is True
    assert niche_filter.gate("AI-агенты в IDE: как это работает", source="t") is True
    assert niche_filter.gate("Программирование без багов", source="t") is True


def test_off_niche_dropped_in_strict_mode(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "ai,python,программ")
    monkeypatch.setattr(niche_filter.settings, "NICHE_STRICT_MODE", True)
    # The exact regression we're guarding against — historical-fact drift.
    assert niche_filter.gate("5 фактов о молодом фельдмаршале", source="comment-topic") is False
    assert niche_filter.gate("Лучшие рецепты борща", source="trends") is False


def test_off_niche_allowed_when_strict_off(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "ai,python")
    monkeypatch.setattr(niche_filter.settings, "NICHE_STRICT_MODE", False)
    assert niche_filter.gate("История Древнего Рима", source="t") is True


def test_substring_match_handles_morphology(monkeypatch):
    """The list 'программ' should match programming-derived words."""
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "программ")
    assert niche_filter.matches_niche("Программирование — что нового") is True
    assert niche_filter.matches_niche("Программист всегда прав") is True
    assert niche_filter.matches_niche("Кулинария") is False


def test_empty_topic_rejected(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "ai")
    assert niche_filter.gate("", source="t") is False
    assert niche_filter.gate(None, source="t") is False  # type: ignore[arg-type]


def test_get_keywords_normalizes(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS",
                        "  AI , Python ,программ,,  GPT  ")
    kws = niche_filter.get_keywords()
    assert "ai" in kws
    assert "python" in kws
    assert "программ" in kws
    assert "gpt" in kws
    assert "" not in kws


def test_case_insensitive_match(monkeypatch):
    monkeypatch.setattr(niche_filter.settings, "NICHE_KEYWORDS", "AI")
    assert niche_filter.matches_niche("AI is taking over") is True
    assert niche_filter.matches_niche("ai is taking over") is True
    assert niche_filter.matches_niche("Ai Is Taking Over") is True
