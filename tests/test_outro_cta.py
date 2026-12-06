"""Tests for core.outro_cta provider bandit + render."""
import random

import pytest

from core import outro_cta
from config import settings


@pytest.fixture(autouse=True)
def _reset_log(monkeypatch, tmp_path):
    monkeypatch.setattr(outro_cta, "LOG_PATH", tmp_path / "log.yaml")
    yield


def test_no_providers_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_PROVIDERS", [])
    assert outro_cta.pick_provider() is None
    assert outro_cta.build_outro() is None


def test_provider_skipped_without_url(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_PROVIDERS", ["patreon"])
    monkeypatch.setattr(settings, "PATREON_URL", "")
    assert outro_cta.pick_provider() is None


def test_telegram_picked_when_url_set(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_PROVIDERS", ["telegram"])
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "https://t.me/x")
    assert outro_cta.pick_provider() == "telegram"


def test_membership_no_url_required(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_PROVIDERS", ["membership"])
    assert outro_cta.pick_provider() == "membership"


def test_render_substitutes_url(monkeypatch):
    monkeypatch.setattr(settings, "PATREON_URL", "https://patreon.com/me")
    text = outro_cta.render("patreon", lang="en")
    assert text and "https://patreon.com/me" in text


def test_render_membership_no_url():
    text = outro_cta.render("membership", lang="en")
    assert text and "Join" in text


def test_record_impression_and_click(monkeypatch):
    outro_cta.record_impression("telegram")
    outro_cta.record_impression("telegram")
    outro_cta.record_click("telegram")
    log = outro_cta._load_log()["impressions"]["telegram"]
    assert log["impressions"] == 2
    assert log["clicks"] == 1


def test_build_outro_disabled(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_ENABLED", False)
    assert outro_cta.build_outro() is None


def test_pick_provider_epsilon_uses_random(monkeypatch):
    monkeypatch.setattr(settings, "OUTRO_CTA_PROVIDERS", ["telegram", "membership"])
    monkeypatch.setattr(settings, "TELEGRAM_CHANNEL_URL", "https://t.me/x")
    # Force epsilon=1.0 → always random
    random.seed(0)
    chosen = outro_cta.pick_provider(epsilon=1.0)
    assert chosen in ("telegram", "membership")
