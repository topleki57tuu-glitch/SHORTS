"""Tests for core.multi_channel context overlay."""
from pathlib import Path

import pytest
import yaml

from core import multi_channel
from config import settings


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    p = tmp_path / "channels.yaml"
    p.write_text(yaml.safe_dump({
        "channels": [
            {"id": "ru", "name": "Russian Channel",
             "overrides": {"CONTENT_LANGUAGE": "ru", "BRAND_NAME": "RuBot"}},
            {"id": "en", "name": "English Channel",
             "overrides": {"CONTENT_LANGUAGE": "en", "BRAND_NAME": "EnBot"}},
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(multi_channel, "CHANNELS_PATH", p)
    yield


def test_load_channels():
    chs = multi_channel.load_channels()
    assert len(chs) == 2
    assert {c["id"] for c in chs} == {"ru", "en"}


def test_get_channel():
    assert multi_channel.get_channel("ru")["name"] == "Russian Channel"
    assert multi_channel.get_channel("nope") is None


def test_list_channel_ids():
    assert sorted(multi_channel.list_channel_ids()) == ["en", "ru"]


def test_context_applies_overrides():
    monkeypatch_lang = settings.CONTENT_LANGUAGE
    with multi_channel.channel_context("en") as ch:
        assert multi_channel.current_channel_id() == "en"
        assert multi_channel.get_setting("CONTENT_LANGUAGE") == "en"
        assert multi_channel.get_setting("BRAND_NAME") == "EnBot"
    # Out of context, falls through to global settings.
    assert multi_channel.current_channel_id() is None
    assert multi_channel.get_setting("CONTENT_LANGUAGE") == monkeypatch_lang


def test_nested_contexts():
    with multi_channel.channel_context("ru"):
        assert multi_channel.get_setting("BRAND_NAME") == "RuBot"
        with multi_channel.channel_context("en"):
            assert multi_channel.get_setting("BRAND_NAME") == "EnBot"
        assert multi_channel.get_setting("BRAND_NAME") == "RuBot"


def test_unknown_channel_raises():
    with pytest.raises(KeyError):
        with multi_channel.channel_context("zz"):
            pass


def test_get_setting_falls_back_to_default():
    val = multi_channel.get_setting("__nope__", default="fallback")
    assert val == "fallback"
