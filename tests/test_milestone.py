"""Tests for core.milestone."""
import pytest

from core import milestone


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(milestone, "LOG_PATH", tmp_path / "ms.yaml")
    yield


def test_already_fired_starts_false():
    assert milestone.already_fired(1000) is False


def test_record_fired_idempotent():
    milestone._record_fired(1000)
    assert milestone.already_fired(1000) is True
    milestone._record_fired(5000)
    assert milestone.already_fired(5000) is True
    assert milestone.already_fired(1000) is True


def test_build_topic_text_ru():
    txt = milestone._build_topic_text(10000, "ru")
    assert "10 000" in txt or "10000" in txt
    assert "подписчиков" in txt


def test_build_topic_text_en():
    txt = milestone._build_topic_text(50000, "en")
    assert "50,000" in txt
    assert "subscribers" in txt
