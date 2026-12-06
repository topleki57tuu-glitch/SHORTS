"""Unit tests for core.title_perf (CH)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import title_perf as tp  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(tp, "PERF_PATH", tmp_path / "tp.yaml")
    yield


def test_classify_number_and_question():
    tags = tp.classify_title("3 ошибки, которые делает каждый? 🚀")
    assert "has_number" in tags
    assert "has_question" in tags
    assert "has_emoji" in tags


def test_classify_caps_word():
    tags = tp.classify_title("Это БОЛЬШАЯ проблема для Python разработчиков")
    assert "all_caps_word" in tags


def test_classify_short_and_long():
    short = tp.classify_title("Короткий")
    long_t = tp.classify_title("a" * 80)
    assert "len_short" in short
    assert "len_long" in long_t


def test_classify_verb_prefix_ru():
    tags = tp.classify_title("Перестань делать это")
    assert "starts_with_verb" in tags


def test_classify_verb_prefix_en():
    tags = tp.classify_title("Stop doing this immediately")
    assert "starts_with_verb" in tags


def test_classify_colon():
    assert "has_colon" in tp.classify_title("Python: 3 ошибки")


def test_empty_title_no_tags():
    assert tp.classify_title("") == []


def test_refresh_weights_with_synthetic_data(monkeypatch):
    # Plant local title log: vid_id -> title.
    samples = [
        (1, "Что делать? Урок 1", 0.10),
        (2, "Где найти ответ?", 0.09),
        (3, "Зачем тебе это?", 0.11),
        (4, "Урок Python для всех", 0.02),
        (5, "Простой совет для девов", 0.01),
        (6, "Длинный текст вступления", 0.02),
    ]
    for vid, title, _ctr in samples:
        tp.record_title(vid, title)
    rows = [(vid, ctr) for vid, _t, ctr in samples]

    class _Q:
        def filter(self, *a, **k): return self
        def all(self): return rows

    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return _Q()

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    w = tp.refresh_weights()
    assert "has_question" in w
    # Question titles should have meaningfully higher weight than plain ones.
    assert w["has_question"] > 0.5


def test_best_patterns_returns_descending():
    # Plant weights manually.
    tp._save({"weights": {"a": 0.9, "b": 0.5, "c": 0.7}, "detail": {}})
    top = tp.best_patterns(top_k=2)
    assert top == ["a", "c"]
