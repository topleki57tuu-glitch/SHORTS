"""Unit tests for core.telegram_bot — DM auto-engagement helpers."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import telegram_bot  # noqa: E402


def test_deep_link_empty_when_username_missing(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_USERNAME", "")
    assert telegram_bot.deep_link("prompts") == ""


def test_deep_link_strips_at_sign(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_USERNAME", "@aidevbot")
    assert telegram_bot.deep_link("prompts") == "https://t.me/aidevbot?start=prompts"


def test_deep_link_default_key(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_USERNAME", "aidevbot")
    assert telegram_bot.deep_link() == "https://t.me/aidevbot?start=prompts"


def test_record_start_marks_new_user(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    is_new = telegram_bot._record_start(123, "alice", "prompts")
    assert is_new is True
    is_new2 = telegram_bot._record_start(123, "alice", "prompts")
    assert is_new2 is False  # second call same chat_id
    assert telegram_bot._record_start(456, "bob", "default") is True


def test_stats_aggregates_by_source_key(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    telegram_bot._record_start(1, "a", "prompts")
    telegram_bot._record_start(2, "b", "prompts")
    telegram_bot._record_start(3, "c", "default")
    s = telegram_bot.stats()
    assert s["users_total"] == 3
    assert s["starts_total"] == 3
    assert s["by_source_key"]["prompts"] == 2
    assert s["by_source_key"]["default"] == 1


def test_messages_for_falls_back_to_default(tmp_path, monkeypatch):
    p = tmp_path / "lead.yaml"
    p.write_text("default:\n  - text: hi\nprompts:\n  - text: prompt\n", encoding="utf-8")
    monkeypatch.setattr(telegram_bot, "LEAD_PATH", p)
    msgs = telegram_bot._messages_for("nonexistent_key")
    assert len(msgs) == 1
    assert msgs[0]["text"] == "hi"


def test_messages_for_specific_key(tmp_path, monkeypatch):
    p = tmp_path / "lead.yaml"
    p.write_text("default:\n  - text: hi\nprompts:\n  - text: PROMPT_CONTENT\n", encoding="utf-8")
    monkeypatch.setattr(telegram_bot, "LEAD_PATH", p)
    msgs = telegram_bot._messages_for("prompts")
    assert msgs[0]["text"] == "PROMPT_CONTENT"


def test_start_background_skips_when_no_token(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(telegram_bot, "_started", False)
    assert telegram_bot.start_background() is False


def test_start_background_skips_when_disabled(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "abc:xyz")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_DM_ENABLED", False)
    monkeypatch.setattr(telegram_bot, "_started", False)
    assert telegram_bot.start_background() is False


def test_record_start_marks_subscribed(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    telegram_bot._record_start(1, "a", "prompts")
    data = telegram_bot._load_users()
    assert data["users"]["1"]["subscribed"] is True


def test_set_subscribed_toggles(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    telegram_bot._record_start(1, "a", "prompts")
    telegram_bot._set_subscribed(1, False)
    assert telegram_bot._load_users()["users"]["1"]["subscribed"] is False
    telegram_bot._set_subscribed(1, True)
    assert telegram_bot._load_users()["users"]["1"]["subscribed"] is True


def test_set_subscribed_unknown_user_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    telegram_bot._set_subscribed(999, False)  # must not raise
    assert telegram_bot._load_users()["users"] == {}


def test_stats_includes_subscribed_count(tmp_path, monkeypatch):
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    telegram_bot._record_start(1, "a", "prompts")
    telegram_bot._record_start(2, "b", "prompts")
    telegram_bot._set_subscribed(2, False)
    s = telegram_bot.stats()
    assert s["subscribed_total"] == 1
    assert s["users_total"] == 2


def test_broadcast_no_token_returns_error(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "")
    res = telegram_bot.broadcast_new_video("dQw4w9WgXcQ", "Test")
    assert res["sent"] == 0
    assert res.get("error") == "no_token"


def test_broadcast_disabled_flag(monkeypatch):
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "abc:xyz")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BROADCAST_ENABLED", False)
    res = telegram_bot.broadcast_new_video("dQw4w9WgXcQ", "Test")
    assert res.get("error") == "disabled"


def test_broadcast_skips_unsubscribed(tmp_path, monkeypatch):
    """Verify unsubscribed users are not contacted."""
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "abc:xyz")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BROADCAST_ENABLED", True)
    telegram_bot._record_start(1, "a", "prompts")
    telegram_bot._record_start(2, "b", "prompts")
    telegram_bot._set_subscribed(2, False)

    sent_to: list[int] = []
    monkeypatch.setattr(
        telegram_bot, "_send_message",
        lambda chat_id, text, parse_mode="HTML": (sent_to.append(chat_id), True)[1]
    )
    res = telegram_bot.broadcast_new_video("dQw", "Test")
    assert sent_to == [1]  # only the subscribed user
    assert res["sent"] == 1
    assert res["skipped"] == 1


def test_broadcast_auto_unsubscribes_blocked_users(tmp_path, monkeypatch):
    """When sendMessage fails (e.g. user blocked bot), they get unsubscribed."""
    monkeypatch.setattr(telegram_bot, "USERS_PATH", tmp_path / "u.yaml")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BOT_TOKEN", "abc:xyz")
    monkeypatch.setattr(telegram_bot.settings, "TELEGRAM_BROADCAST_ENABLED", True)
    telegram_bot._record_start(1, "a", "prompts")

    monkeypatch.setattr(
        telegram_bot, "_send_message",
        lambda chat_id, text, parse_mode="HTML": False
    )
    res = telegram_bot.broadcast_new_video("dQw", "Test")
    assert res["failed"] == 1
    # Auto-unsub on failure
    assert telegram_bot._load_users()["users"]["1"]["subscribed"] is False


def test_help_text_mentions_all_commands():
    h = telegram_bot._help_text()
    for c in ["/promts", "/latest", "/channel", "/stop", "/help"]:
        assert c in h
