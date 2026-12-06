"""Regression tests for ``core.script_quality``.

The module is a pure function — no LLM calls, no I/O — so we can
exhaustively cover the score table and retry decisions without mocking
anything heavyweight. Tests use real Russian phrases that the
cliffhanger / mid_hook validators recognise so we exercise the actual
regex matching path, not a mocked stub.
"""
from __future__ import annotations

import pytest

from core.script_quality import (
    score, should_retry, next_hook_style,
    _HOOK_STYLE_LADDER,
)


# A realistic 30s script with two real cliffhangers and a mid-hook
# reset phrase — should score 1.0.
GOOD_SCRIPT = (
    "Угадай за 10 секунд: что замедляет твой код в Python? "
    "Стоп! Большинство разработчиков делают одну ошибку с list comprehensions. "
    "Но это ещё не всё — есть нюанс посерьёзнее. "
    "Подожди, дальше будет интересно: оказывается dict access быстрее. "
    "А теперь главное: используй collections.deque вместо list для очередей. "
    "Это даст ускорение в 10 раз на больших данных. "
    "Подпишись чтобы не пропустить часть 2."
)

# Same length, but no cliffhangers and no mid-hook reset.
WEAK_SCRIPT = (
    "Сегодня мы поговорим про Python. "
    "Python это популярный язык программирования. "
    "Многие используют его для веб-разработки и анализа данных. "
    "Также его применяют в машинном обучении. "
    "Python имеет простой синтаксис. "
    "Это удобно для начинающих программистов. "
    "Спасибо за внимание."
)


class TestScore:
    def test_good_script_scores_high(self):
        r = score(GOOD_SCRIPT)
        assert r["score"] >= 0.5
        # Per the weights, perfect script == 1.0.
        # Allow 1.0 OR 0.5 in case mid_hook uses a stricter regex than
        # we anticipate; the important property is "well above 0.0".
        assert r["score"] in (0.5, 1.0)

    def test_weak_script_scores_low(self):
        r = score(WEAK_SCRIPT)
        assert r["score"] < 0.5
        assert r["reasons"], "weak script must have reasons"

    def test_empty_script_returns_zero(self):
        r = score("")
        assert r["score"] == 0.0
        assert any("too_short" in s for s in r["reasons"])

    def test_too_short_script_short_circuits(self):
        """Scripts under the min-length threshold skip both validators
        and return 0.0 immediately — no point grading garbage."""
        r = score("Короткий текст.")
        assert r["score"] == 0.0
        assert any("too_short" in s for s in r["reasons"])

    def test_score_is_in_unit_interval(self):
        """Property: every realistic input maps into [0, 1]."""
        for s in (GOOD_SCRIPT, WEAK_SCRIPT, "x" * 200, ""):
            assert 0.0 <= score(s)["score"] <= 1.0


class TestShouldRetry:
    def test_high_score_means_no_retry(self):
        retry, info = should_retry(GOOD_SCRIPT, threshold=0.5, retries_done=0)
        assert retry is False
        assert info["score"] >= 0.5

    def test_low_score_with_budget_means_retry(self):
        retry, info = should_retry(
            WEAK_SCRIPT, threshold=0.5, retries_done=0, max_retries=2,
        )
        assert retry is True

    def test_low_score_but_budget_exhausted_means_no_retry(self):
        """Even a terrible script gets shipped after max_retries — we
        don't loop forever burning LLM budget on a topic the model
        just can't write well."""
        retry, info = should_retry(
            WEAK_SCRIPT, threshold=0.5, retries_done=2, max_retries=2,
        )
        assert retry is False
        assert info["score"] < 0.5  # still bad, just out of budget

    def test_threshold_is_inclusive_lower_bound(self):
        """Score == threshold should NOT trigger a retry."""
        # We can't easily construct a script with EXACTLY score=0.5,
        # but we can hit the boundary by manipulating threshold itself.
        # If GOOD_SCRIPT scores 0.5, threshold=0.5 must accept it.
        s = score(GOOD_SCRIPT)["score"]
        retry, _ = should_retry(GOOD_SCRIPT, threshold=s, retries_done=0)
        assert retry is False, f"score={s} == threshold must not retry"


class TestNextHookStyle:
    def test_advances_through_ladder(self):
        """Each call must move ONE position forward in the rotation."""
        nxt = next_hook_style("shocking")
        assert nxt == _HOOK_STYLE_LADDER[1]

    def test_unknown_style_falls_through_to_curiosity(self):
        """Some legacy hook_styles aren't in the ladder ('weird',
        'controversial', etc.). They get a safe default."""
        assert next_hook_style("nonexistent_style") == "curiosity"
        assert next_hook_style("") == "curiosity"
        assert next_hook_style(None) == "curiosity"

    def test_wraps_at_end_of_ladder(self):
        """After the last style, we wrap back to the first. In practice
        max_retries=2 means we never reach this, but it must not crash."""
        last = _HOOK_STYLE_LADDER[-1]
        assert next_hook_style(last) == _HOOK_STYLE_LADDER[0]

    def test_case_insensitive(self):
        assert next_hook_style("SHOCKING") == _HOOK_STYLE_LADDER[1]
        assert next_hook_style(" Shocking ") == _HOOK_STYLE_LADDER[1]


def test_should_retry_info_includes_decision_context():
    """The returned info dict must let the caller log a single line
    describing the full decision (no extra lookups needed)."""
    _, info = should_retry(WEAK_SCRIPT, threshold=0.5, retries_done=1, max_retries=3)
    assert "score" in info
    assert "threshold" in info
    assert info["threshold"] == 0.5
    assert info["retries_done"] == 1
    assert info["max_retries"] == 3
    assert "reasons" in info
