"""Tests for core.lead_magnet_pin."""
import pytest

from core import lead_magnet_pin
from config import settings


def test_render_returns_none_without_url(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "")
    assert lead_magnet_pin.render(lang="ru") is None
    assert lead_magnet_pin.render(lang="en") is None


def test_render_substitutes_url_ru(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "https://t.me/test")
    monkeypatch.setattr(settings, "TELEGRAM_LEAD_MAGNET_RU", "")
    text = lead_magnet_pin.render(lang="ru")
    assert text is not None
    assert "https://t.me/test" in text


def test_render_uses_explicit_template(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "https://t.me/x")
    monkeypatch.setattr(
        settings, "TELEGRAM_LEAD_MAGNET_RU", "Канал: {url}"
    )
    text = lead_magnet_pin.render(lang="ru")
    assert text == "Канал: https://t.me/x"


def test_render_appends_url_when_no_placeholder(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "https://t.me/x")
    monkeypatch.setattr(
        settings, "TELEGRAM_LEAD_MAGNET_RU", "Заходи в канал"
    )
    text = lead_magnet_pin.render(lang="ru")
    assert text and "https://t.me/x" in text
    assert text.startswith("Заходи в канал")


def test_already_posted_idempotent(monkeypatch, tmp_path):
    log = tmp_path / "lm.yaml"
    monkeypatch.setattr(lead_magnet_pin, "LOG_PATH", log)
    assert lead_magnet_pin.already_posted("vid123") is False
    lead_magnet_pin._record("vid123", "cm1", "hi")
    assert lead_magnet_pin.already_posted("vid123") is True
    assert lead_magnet_pin.already_posted("vid999") is False
