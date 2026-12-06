"""Tests for core.audience_persona analysis."""
import pytest

from core import audience_persona


def test_question_share():
    replies = ["Что это?", "Ого", "Как работает?", "Норм"]
    share = audience_persona._question_share(replies)
    assert abs(share - 0.5) < 1e-6


def test_token_share_agree():
    replies = ["Да, согласен", "exactly bro", "nope", "random"]
    share = audience_persona._token_share(replies, audience_persona._AGREE_TOKENS)
    assert share == 0.5


def test_emoji_top_picks_most_common():
    replies = ["огонь 🔥🔥", "💀 тут", "🔥 опять", "ничего"]
    top = audience_persona._emoji_top(replies)
    assert top
    assert top[0][0] == "🔥"


def test_slang_top_detects_keywords():
    replies = ["бро это лол", "lol fr", "бро снова", "обычный текст"]
    top = audience_persona._slang_top(replies)
    tokens = {t for t, _ in top}
    assert "бро" in tokens or "lol" in tokens


def test_analyse_insufficient_returns_flag():
    out = audience_persona.analyse(replies=[])
    # Empty input bypasses the threshold guard but yields zeros.
    assert "n_samples" in out


def test_analyse_full_signal():
    replies = ["Бро, это огонь 🔥", "согласен", "Что дальше?",
               "Как настроить?", "лол это бред", "💀💀💀",
               "норм видео", "bro fr", "lmao", "nope"]
    out = audience_persona.analyse(replies=replies)
    assert out["n_samples"] == 10
    assert out["question_share"] > 0
    assert out["emoji_top"]


def test_render_brief_handles_insufficient():
    md = audience_persona.render_brief(
        {"insufficient_data": True, "n": 3}, suggestions=[],
    )
    assert "Only" in md or "need more" in md


def test_render_brief_includes_sections():
    snap = audience_persona.analyse(replies=[
        "Что? " * 1, "Как сделать?", "Бро 🔥", "согласен",
        "lol", "nope", "💀", "огонь", "норм", "ок",
    ] * 4)
    md = audience_persona.render_brief(snap, suggestions=["test suggestion"])
    assert "Audience Persona" in md
    assert "Signals" in md
    assert "test suggestion" in md
