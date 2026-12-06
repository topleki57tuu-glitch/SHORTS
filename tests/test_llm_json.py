"""Unit tests for core.llm_json — tolerant LLM JSON parser."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.llm_json import loads_lenient, strip_fences  # noqa: E402


def test_clean_json_object():
    assert loads_lenient('{"a": 1, "b": "x"}') == {"a": 1, "b": "x"}


def test_clean_json_array():
    assert loads_lenient('["a", "b"]') == ["a", "b"]


def test_strip_fences_json_block():
    raw = "```json\n{\"a\": 1}\n```"
    assert strip_fences(raw) == '{"a": 1}'


def test_strip_fences_plain_block():
    raw = "```\n{\"a\": 1}\n```"
    assert strip_fences(raw) == '{"a": 1}'


def test_handles_fenced_input():
    raw = '```json\n{"titles": ["a"]}\n```'
    assert loads_lenient(raw) == {"titles": ["a"]}


def test_recovers_from_trailing_prose():
    """This is the bug that bit us — LLM adds prose after the JSON."""
    raw = '{"titles": ["a"], "description": "d"} Hope this helps!'
    out = loads_lenient(raw)
    assert out == {"titles": ["a"], "description": "d"}


def test_recovers_from_leading_prose():
    raw = "Sure, here's the JSON: {\"titles\": [\"a\"]}"
    out = loads_lenient(raw)
    assert out == {"titles": ["a"]}


def test_recovers_from_double_json():
    """Some LLMs emit a second object after a newline."""
    raw = '{"titles": ["first"]}\n{"titles": ["second"]}'
    out = loads_lenient(raw)
    assert out == {"titles": ["first"]}


def test_empty_string_returns_default():
    assert loads_lenient("") is None
    assert loads_lenient("", default={}) == {}


def test_whitespace_only_returns_default():
    assert loads_lenient("   \n  ") is None


def test_unrecoverable_returns_default():
    assert loads_lenient("not json at all", default=[]) == []


def test_array_with_trailing_text():
    raw = '["a", "b", "c"] (these are the keywords)'
    assert loads_lenient(raw) == ["a", "b", "c"]


def test_nested_braces_dont_confuse():
    raw = '{"outer": {"inner": [1, 2, 3]}} blah'
    out = loads_lenient(raw)
    assert out == {"outer": {"inner": [1, 2, 3]}}
