"""Unit tests for core.keyword_palette."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import keyword_palette as kp  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(kp, "CONFIG_PATH", tmp_path / "kw.yaml")
    yield


def test_default_yaml_auto_created():
    _ = kp._load()
    assert kp.CONFIG_PATH.exists()


def test_classify_number_for_digits():
    assert kp.classify("87%") == "number"
    assert kp.classify("2017") == "number"
    assert kp.classify("$1.2B") == "number"


def test_classify_warning_stems():
    assert kp.classify("ошибка") == "warning"
    assert kp.classify("ошибки") == "warning"
    assert kp.classify("ловушка") == "warning"
    assert kp.classify("error") == "warning"


def test_classify_win_stems():
    assert kp.classify("решение") == "win"
    assert kp.classify("лайфхак") == "win"
    assert kp.classify("hack") == "win"


def test_classify_proper_brand():
    assert kp.classify("Google") == "proper"
    assert kp.classify("OpenAI") == "proper"


def test_classify_emphasis_allcaps():
    assert kp.classify("ВСЕГДА") == "emphasis"
    assert kp.classify("NEVER") == "emphasis"


def test_classify_emphasis_stems():
    assert kp.classify("никогда") == "emphasis"
    assert kp.classify("теперь") == "emphasis"
    # "впервые" lives in BOTH the "win" list and EMPHASIS_STEMS; "win" wins
    # because it's checked first — that's the desired semantic priority.
    assert kp.classify("впервые") == "win"


def test_classify_plain_for_neutral_word():
    assert kp.classify("посмотрел") == "plain"
    assert kp.classify("вчера") == "plain"


def test_color_for_returns_distinct_palettes():
    warn = kp.color_for("ошибка")[0]
    win = kp.color_for("решение")[0]
    plain = kp.color_for("какое-то")[0]
    # Each palette has a unique RGB.
    assert warn != win != plain


def test_color_for_unknown_falls_back_to_plain():
    color, capsule = kp.color_for("какое-то")
    assert color == kp.COLORS["plain"][0]
    assert capsule == kp.COLORS["plain"][1]


def test_classify_lists_override(tmp_path, monkeypatch):
    """User-extended yaml is honoured."""
    cfg = tmp_path / "kw.yaml"
    monkeypatch.setattr(kp, "CONFIG_PATH", cfg)
    cfg.write_text(
        "warning:\n  - котлета\n"
        "win: []\n"
        "proper_hints: []\n",
        encoding="utf-8",
    )
    assert kp.classify("котлета") == "warning"
