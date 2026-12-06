"""Unit tests for core.open_loop."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import open_loop as ol  # noqa: E402


def test_question_first_sentence_is_open_loop():
    assert ol.has_open_loop("Знаешь почему всё пошло не так? Сейчас разберём.")


def test_marker_phrase_is_open_loop():
    assert ol.has_open_loop(
        "Досмотри до конца — узнаешь, как этого избежать. Дальше будет глубже."
    )


def test_plain_statement_not_open_loop():
    assert not ol.has_open_loop("Сегодня говорим о Python. Это интересная тема.")


def test_ensure_open_loop_prepends_when_missing():
    s = "Сегодня говорим о Python. Это интересная тема."
    out = ol.ensure_open_loop(s)
    assert out != s
    # New text must have the loop marker / question.
    assert ol.has_open_loop(out)
    # Original content preserved.
    assert s.strip() in out


def test_ensure_open_loop_noop_when_present():
    s = "Что произошло на самом деле? Сейчас покажу."
    assert ol.ensure_open_loop(s) == s


def test_english_script_gets_english_opener():
    s = "Today we look at Python. It is interesting."
    out = ol.ensure_open_loop(s)
    assert out != s
    # Should NOT contain Cyrillic in the prepended opener.
    head = out.split(".")[0]
    assert not any("а" <= c.lower() <= "я" for c in head)


def test_prompt_fragment_has_required_marker():
    p = ol.prompt_fragment()
    assert "OPEN LOOP" in p or "open loop" in p.lower()
