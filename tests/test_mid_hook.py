"""Tests for DG — mid-hook reset injector."""
from core import mid_hook as mh


def test_has_reset_ru():
    assert mh.has_reset("Подожди, сейчас будет самое важное.")
    assert mh.has_reset("Но главное ещё впереди.")
    assert mh.has_reset("Стоп. Это надо услышать.")


def test_has_reset_en():
    assert mh.has_reset("Wait, here's the kicker.")
    assert mh.has_reset("Stay with me — but here's where it gets weird.")


def test_has_reset_negative():
    assert not mh.has_reset("Просто рассказ без перебивки.")
    assert not mh.has_reset("Plain narration with nothing intriguing.")


def test_prompt_fragment_short_video_returns_empty():
    assert mh.prompt_fragment(target_duration_s=15.0) == ""


def test_prompt_fragment_includes_target_seconds():
    frag = mh.prompt_fragment(target_duration_s=30.0)
    assert "8" in frag
    assert "MID-HOOK" in frag


def test_validate_short_video_does_not_require():
    r = mh.validate("anything", target_duration_s=15.0)
    assert not r["required"]
    assert r["ok"]


def test_validate_long_video_with_reset_passes():
    r = mh.validate("Hook... Подожди, главное впереди... финал.",
                     target_duration_s=30.0)
    assert r["required"]
    assert r["ok"]


def test_validate_long_video_missing_reset_fails():
    r = mh.validate("Hook без перебивки. Просто текст. Конец.",
                     target_duration_s=30.0)
    assert r["required"]
    assert not r["ok"]


def test_find_reset_position_picks_closest_word():
    words = [
        {"word": "a", "start": 0.5},
        {"word": "b", "start": 4.0},
        {"word": "c", "start": 8.2},
        {"word": "d", "start": 12.0},
    ]
    idx = mh.find_reset_position(words, target_s=8.0)
    assert idx == 2
