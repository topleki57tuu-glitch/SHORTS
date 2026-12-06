"""Unit tests for core.viral_templates (CB)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import viral_templates as vt  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(vt, "PERF_PATH", tmp_path / "perf.yaml")
    yield


def test_templates_load_non_empty():
    pool = vt.list_templates()
    assert len(pool) >= 5
    ids = {t["id"] for t in pool}
    assert "pov_protagonist" in ids
    assert "wait_for_it" in ids


def test_pick_returns_valid_template():
    t = vt.pick_template(epsilon=1.0)  # force random
    assert t and t.get("id") in vt.template_ids()


def test_pick_filters_by_lang():
    t = vt.pick_template(epsilon=1.0, lang="ru")
    assert t and (t.get("target_lang") in ("any", "ru"))


def test_matches_template_positive():
    tmpl = vt.get_template("pov_protagonist")
    assert tmpl
    assert vt.matches_template(
        "POV: ты — джун перед прод-релизом. Что делаешь?",
        tmpl,
    )


def test_matches_template_negative():
    tmpl = vt.get_template("pov_protagonist")
    assert not vt.matches_template("Обычное вступление без шаблона.", tmpl)


def test_prompt_fragment_contains_instruction():
    tmpl = vt.get_template("wait_for_it")
    frag = vt.prompt_fragment(tmpl)
    assert "VIRAL TEMPLATE" in frag
    assert "Wait for it" in frag or "wait for it" in frag.lower()


def test_record_and_load_choice():
    vt.record_choice(101, "pov_protagonist")
    perf = vt._load_perf()
    assert perf["videos"]["101"] == "pov_protagonist"


def test_contrarian_validation_pattern_endings():
    tmpl = vt.get_template("contrarian_claim")
    assert tmpl
    assert vt.matches_template("Все, кто учит Python через книги, теряют время.", tmpl)
    assert vt.matches_template("Wrong move!", tmpl)
    assert not vt.matches_template("А ты как думаешь?", tmpl)
