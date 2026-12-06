"""Unit tests for core.micro_conflicts."""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent));

from core import micro_conflicts as mc  # noqa: E402


def test_short_script_no_injection():
    s = "Это слишком короткий скрипт."
    out, n = mc.inject(s)
    assert n == 0
    assert out == s


def test_flat_script_gets_injection():
    beats = [
        "Сегодня поговорим о новой технологии.",
        "Она появилась всего несколько лет назад и быстро стала популярной.",
        "Многие компании уже используют её в своих продуктах.",
        "Разработчики получают доступ к новым возможностям.",
        "Это упрощает создание сложных приложений.",
        "Подпишись чтобы не пропустить разбор.",
    ]
    s = " ".join(beats)
    out, n = mc.inject(s, rng=random.Random(0))
    assert n >= 1
    # Connector words must appear somewhere.
    assert any(c.lower() in out.lower() for c in mc.CONNECTORS_RU)


def test_already_tense_skips_injection():
    s = (
        "Но это ещё не всё. Однако никто этого не замечает. "
        "Зато результат поражает. Подвох в том, что..."
    )
    out, n = mc.inject(s, rng=random.Random(0))
    # Both beats around every gap have tension markers → no insertions.
    assert n == 0
    assert out == s


def test_respects_max_injections():
    beats = ["Длинное предложение номер " + str(i) + " без контраста." for i in range(20)]
    s = " ".join(beats)
    out, n = mc.inject(s, max_injections=2, rng=random.Random(0))
    assert n <= 2


def test_english_script_uses_english_connectors():
    beats = [
        "Today we explore a new framework.",
        "It works on every operating system available now.",
        "Many teams already adopted it in production.",
        "The performance gains are very significant.",
        "It simplifies a lot of common tasks.",
        "Subscribe for more deep dives.",
    ]
    s = " ".join(beats)
    out, n = mc.inject(s, rng=random.Random(0))
    if n > 0:
        any_en = any(c in out for c in mc.CONNECTORS_EN)
        any_ru = any(c in out for c in mc.CONNECTORS_RU)
        assert any_en
        assert not any_ru
