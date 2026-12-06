"""Unit tests for core.reveal_delay."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import reveal_delay as rd  # noqa: E402


def _script(*beats: str) -> str:
    return " ".join(beats)


def test_payoff_at_end_is_ok():
    s = _script(
        "Знаешь почему?",
        "Дело в одной детали.",
        "Многие игнорируют этот шаг.",
        "Эта ошибка тиражируется годами.",
        "Вот почему всё пошло не так.",
    )
    ok, info = rd.validate(s)
    assert ok
    assert info["payoff_idx"] == 4


def test_no_payoff_marker_flags_regenerate():
    s = _script("Это просто история.", "Без явной разгадки.", "Подпишись.")
    ok, info = rd.validate(s)
    assert not ok
    assert info["reason"] == "no_payoff"


def test_payoff_leaks_early():
    s = _script(
        "Вот почему всё пошло не так.",
        "Это случилось внезапно.",
        "Многие пострадали.",
        "Никто не был готов.",
        "Подпишись на канал.",
    )
    ok, info = rd.validate(s)
    assert not ok
    assert info["reason"] == "leaked_early"
    assert info["payoff_idx"] == 0


def test_fix_moves_leaked_payoff_to_tail():
    s = _script(
        "Вот почему всё рухнуло.",
        "Сначала был успех.",
        "Потом провал.",
        "Все были в шоке.",
        "Конец истории.",
    )
    new_s, changed, info = rd.fix(s)
    assert changed
    assert info["action"] == "moved_payoff_to_tail"
    # Payoff sentence should be near the end now.
    beats = [b.strip() for b in new_s.split(".") if b.strip()]
    assert "Вот почему" in beats[-1] or "Вот почему" in beats[-2]


def test_fix_preserves_cta_at_tail():
    s = _script(
        "Вот почему всё рухнуло.",
        "Это было видно с самого начала.",
        "Никто не послушал.",
        "Урок был жёстким.",
        "Подпишись чтобы не пропустить.",
    )
    new_s, changed, info = rd.fix(s)
    assert changed
    # Last beat must still be the CTA.
    beats = [b.strip() for b in new_s.split(".") if b.strip()]
    assert "одпишись" in beats[-1]


def test_short_script_passes():
    s = _script("Слишком коротко.", "Совсем мало.")
    ok, info = rd.validate(s)
    assert ok
    assert info["reason"] == "too_short"


def test_fix_noop_when_already_ok():
    s = _script(
        "Знаешь почему?",
        "Сначала шло хорошо.",
        "Потом всё изменилось.",
        "Команда устала.",
        "Вот почему проект закрыли.",
    )
    new_s, changed, info = rd.fix(s)
    assert not changed
    assert new_s == s
