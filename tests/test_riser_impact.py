"""Тесты для riser+impact логики в core.sfx_overlay."""
from __future__ import annotations

import pytest

from core.sfx_overlay import _collect_riser_impact_seconds


# ─────────────────────── _collect_riser_impact_seconds

def _w(word: str, t: float, dur: float = 0.3) -> dict:
    return {"word": word, "start": t, "end": t + dur}


def test_collect_riser_impact_cliffhanger_markers():
    """Маркер «но вот» порождает timestamp на следующее слово."""
    script = "Всё шло хорошо, но вот случилось невероятное."
    words = [
        _w("Всё", 0.5), _w("шло", 1.0), _w("хорошо,", 1.5),
        _w("но", 2.0), _w("вот", 2.4),
        _w("случилось", 3.0), _w("невероятное.", 3.6),
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert len(result) >= 1
    # Таймстамп должен быть после маркера «но вот»
    assert all(t > 2.0 for t in result)


def test_collect_riser_impact_ellipsis():
    """Многоточие «…» создаёт ожидание — riser+impact сработает."""
    script = "Он открыл дверь… и увидел будущее."
    words = [
        _w("Он", 0.5), _w("открыл", 1.0), _w("дверь…", 1.5),
        _w("и", 3.0), _w("увидел", 3.4), _w("будущее.", 4.0),
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert len(result) >= 1


def test_collect_riser_impact_dash():
    """Тире «—» создаёт паузу — riser+impact сработает."""
    script = "Результат — ошеломляющий."
    words = [
        _w("Результат", 2.0), _w("—", 2.4),
        _w("ошеломляющий.", 3.0),
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert len(result) >= 1


def test_collect_riser_impact_no_markers():
    """Без маркеров и пауз — пустой результат."""
    script = "Обычный текст без драматических пауз."
    words = [_w("Обычный", 2.0), _w("текст", 2.5)]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert result == []


def test_collect_riser_impact_empty_inputs():
    """Пустые script/words — пустой список."""
    assert _collect_riser_impact_seconds("", [], duration_s=10.0) == []
    assert _collect_riser_impact_seconds("", None, duration_s=10.0) == []
    assert _collect_riser_impact_seconds(None, [], duration_s=10.0) == []


def test_collect_riser_impact_english_markers():
    """Английские маркеры (but here, and then) тоже работают."""
    script = "Everything was normal. And then everything changed."
    words = [
        _w("Everything", 0.5), _w("was", 1.0), _w("normal.", 1.5),
        _w("And", 2.5), _w("then", 3.0),
        _w("everything", 3.5), _w("changed.", 4.0),
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert len(result) >= 1


def test_collect_riser_impact_filters_edges():
    """Таймстампы слишком близко к началу (< 1.5s) или концу отфильтровываются."""
    script = "Но вот старт. А потом — конец."
    words = [
        _w("Но", 0.0), _w("вот", 0.3),
        _w("старт.", 0.6),  # < 1.5s — должен быть отфильтрован
        _w("А", 18.5), _w("потом", 18.8),
        _w("—", 19.0), _w("конец.", 19.5),  # слишком близко к концу (duration=20)
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    # Все результаты должны быть > 1.5 и < duration - 1.0
    for t in result:
        assert t > 1.5
        assert t < 19.0


def test_collect_riser_impact_sorted():
    """Результаты отсортированы по времени."""
    script = "Внимание — результат. Однако есть нюанс."
    words = [
        _w("Внимание", 5.0), _w("—", 5.4),
        _w("результат.", 5.8),
        _w("Однако", 3.0), _w("есть", 3.4),
        _w("нюанс.", 3.8),
    ]
    result = _collect_riser_impact_seconds(script, words, duration_s=20.0)
    assert result == sorted(result)
