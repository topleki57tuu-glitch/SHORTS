"""Tests for admin_state + telegram_admin owner control panel."""
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import admin_state, telegram_admin


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(admin_state, "STATE_PATH", tmp_path / "admin.yaml")
    return tmp_path


# --------------- admin_state ---------------

def test_pause_resume_roundtrip(isolated_state):
    assert not admin_state.is_paused()
    admin_state.pause(2.0)
    assert admin_state.is_paused()
    until = admin_state.paused_until()
    assert until and until > time.time()
    admin_state.resume()
    assert not admin_state.is_paused()
    assert admin_state.paused_until() is None


def test_pause_clamps_negative_and_huge(isolated_state):
    admin_state.pause(-5)
    # Negative clamps to 0 → effectively NOT paused.
    assert not admin_state.is_paused()
    admin_state.pause(999)
    # Huge clamps to 72h max.
    until = admin_state.paused_until()
    assert until <= time.time() + 72 * 3600 + 1


def test_feature_override_set_get_clear(isolated_state):
    assert admin_state.feature_override("PERSONA_ENABLED") is None
    admin_state.set_feature("PERSONA_ENABLED", False)
    assert admin_state.feature_override("PERSONA_ENABLED") is False
    admin_state.set_feature("PERSONA_ENABLED", True)
    assert admin_state.feature_override("PERSONA_ENABLED") is True
    assert admin_state.clear_feature("PERSONA_ENABLED") is True
    assert admin_state.feature_override("PERSONA_ENABLED") is None


def test_feature_override_string_truthy(isolated_state):
    """Tolerate strings that ended up in YAML (yes/no/on/off)."""
    admin_state.set_feature("X", True)
    # Manually inject a string value to simulate hand-edited yaml.
    d = admin_state._load()
    d["feature_flags"]["Y"] = "off"
    admin_state._save(d)
    assert admin_state.feature_override("Y") is False


def test_is_enabled_uses_override_when_present(isolated_state, monkeypatch):
    class _S: PERSONA_ENABLED = True
    monkeypatch.setattr("config.settings", _S)
    # No override → default settings value.
    assert admin_state.is_enabled("PERSONA_ENABLED") is True
    # Override flips it.
    admin_state.set_feature("PERSONA_ENABLED", False)
    assert admin_state.is_enabled("PERSONA_ENABLED") is False


def test_list_features_empty_by_default(isolated_state):
    assert admin_state.list_features() == {}


# --------------- telegram_admin ---------------

@pytest.fixture
def admin_owner(monkeypatch):
    monkeypatch.setattr(telegram_admin.settings, "TELEGRAM_OWNER_CHAT_ID", "12345")
    sent: list = []
    monkeypatch.setattr(telegram_admin, "_send", lambda c, t, parse_mode="HTML", reply_markup=None: sent.append((c, t)))
    return sent


def test_is_owner_matches_int_and_string(monkeypatch):
    monkeypatch.setattr(telegram_admin.settings, "TELEGRAM_OWNER_CHAT_ID", "12345")
    assert telegram_admin.is_owner(12345) is True
    assert telegram_admin.is_owner(99999) is False


def test_is_owner_false_when_not_configured(monkeypatch):
    monkeypatch.setattr(telegram_admin.settings, "TELEGRAM_OWNER_CHAT_ID", "")
    assert telegram_admin.is_owner(12345) is False


def test_try_handle_admin_returns_false_for_non_owner(admin_owner):
    handled = telegram_admin.try_handle_admin(99999, "queue", "")
    assert handled is False
    assert admin_owner == []  # nothing sent to non-owner


def test_try_handle_admin_returns_false_for_unknown_command(admin_owner):
    handled = telegram_admin.try_handle_admin(12345, "definitelyNotACommand", "")
    assert handled is False


def test_try_handle_admin_runs_for_owner(admin_owner):
    handled = telegram_admin.try_handle_admin(12345, "admin_help", "")
    assert handled is True
    assert any("Admin commands" in t for _, t in admin_owner)


def test_pause_command_sets_pause(admin_owner, isolated_state):
    telegram_admin.try_handle_admin(12345, "pause", "1")
    assert admin_state.is_paused()


def test_resume_command_clears_pause(admin_owner, isolated_state):
    admin_state.pause(2)
    telegram_admin.try_handle_admin(12345, "resume", "")
    assert not admin_state.is_paused()


def test_feature_command_on_off_reset(admin_owner, isolated_state):
    telegram_admin.try_handle_admin(12345, "feature", "persona on")
    assert admin_state.feature_override("PERSONA_ENABLED") is True
    telegram_admin.try_handle_admin(12345, "feature", "persona off")
    assert admin_state.feature_override("PERSONA_ENABLED") is False
    telegram_admin.try_handle_admin(12345, "feature", "persona reset")
    assert admin_state.feature_override("PERSONA_ENABLED") is None


def test_feature_command_invalid_value_does_not_set(admin_owner, isolated_state):
    telegram_admin.try_handle_admin(12345, "feature", "persona maybe")
    assert admin_state.feature_override("PERSONA_ENABLED") is None


def test_topic_command_appends_to_queue(admin_owner, isolated_state, tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_admin.settings, "PROMPTS_DIR", tmp_path)
    telegram_admin.try_handle_admin(12345, "topic", "новая тема про AI агентов")
    qpath = tmp_path / "topics_queue.yaml"
    assert qpath.exists()
    import yaml
    data = yaml.safe_load(qpath.read_text(encoding="utf-8"))
    assert data["topics"][0]["topic"] == "новая тема про AI агентов"
    assert data["topics"][0]["_added_via"] == "telegram_admin"


def test_topic_command_rejects_empty(admin_owner, isolated_state):
    telegram_admin.try_handle_admin(12345, "topic", "")
    assert any("Использование" in t for _, t in admin_owner)


def test_features_command_lists_overrides(admin_owner, isolated_state):
    admin_state.set_feature("PERSONA_ENABLED", False)
    admin_state.set_feature("RESEARCH_ENABLED", True)
    telegram_admin.try_handle_admin(12345, "features", "")
    text = "\n".join(t for _, t in admin_owner)
    assert "PERSONA_ENABLED" in text
    assert "RESEARCH_ENABLED" in text


def test_handler_crash_does_not_propagate(admin_owner, isolated_state, monkeypatch):
    def _boom(chat_id, arg):
        raise RuntimeError("kaboom")
    monkeypatch.setitem(telegram_admin._HANDLERS, "stats", _boom)
    handled = telegram_admin.try_handle_admin(12345, "stats", "")
    # Returned True (we accepted the command) but sent an error reply.
    assert handled is True
    assert any("упала" in t for _, t in admin_owner)
