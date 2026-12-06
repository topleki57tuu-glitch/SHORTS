"""Tests for DD — cliffhanger injector."""
from core import cliffhanger as cl


def test_count_zero_for_plain_text():
    assert cl.count_cliffhangers("Просто рассказ без зацепок.") == 0


def test_count_ru_patterns():
    s = "Но это ещё не всё. А дальше я расскажу как.  Подожди, второе важнее."
    assert cl.count_cliffhangers(s) >= 3


def test_count_en_patterns():
    s = "Wait, there's more. But here's the thing. The twist is huge."
    assert cl.count_cliffhangers(s) >= 3


def test_prompt_fragment_scales_with_duration():
    short = cl.prompt_fragment(target_duration_s=15.0)
    assert short == ""  # below threshold

    mid = cl.prompt_fragment(target_duration_s=30.0, spacing_s=7.0)
    assert "3 мини-зацеп" in mid or "2 мини-зацеп" in mid

    long = cl.prompt_fragment(target_duration_s=60.0, spacing_s=7.0)
    assert mid != long
    # Long video should ask for more cliffhangers than mid.
    import re
    n_mid = int(re.search(r"(\d+) мини-зацеп", mid).group(1))
    n_long = int(re.search(r"(\d+) мини-зацеп", long).group(1))
    assert n_long > n_mid


def test_validate_passes_when_enough_present():
    script = (
        "Это первая часть. Но это ещё не всё. "
        "Идём дальше. А сейчас будет самое главное. "
        "Финал. Но второе даже важнее."
    )
    r = cl.validate(script, target_duration_s=30.0)
    assert r["count"] >= 2
    assert r["ok"]


def test_validate_fails_when_missing():
    r = cl.validate("Просто скучный текст без зацепок.", target_duration_s=30.0)
    assert r["count"] == 0
    assert not r["ok"]


def test_validate_skips_short_video():
    r = cl.validate("Короткий ролик.", target_duration_s=15.0)
    assert r["expected"] == 0
