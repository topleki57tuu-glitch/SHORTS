"""Tests for the reply-seeder addition to auto_comment.post_pinned."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import auto_comment


@pytest.mark.asyncio
async def test_make_reply_returns_non_empty(monkeypatch):
    async def _fake_gen(prompt, system):
        return "Сам пробую агентов из openai — стабильно лучше, чем claude в коде. А у вас?"
    monkeypatch.setattr(auto_comment.llm_service, "generate", _fake_gen)
    out = await auto_comment.make_reply("Что лучше: GPT или Claude?", "AI агенты")
    assert "?" in out
    assert len(out) >= 8


@pytest.mark.asyncio
async def test_make_reply_fallback_on_llm_failure(monkeypatch):
    async def _err(prompt, system):
        raise RuntimeError("api down")
    monkeypatch.setattr(auto_comment.llm_service, "generate", _err)
    out = await auto_comment.make_reply("parent", "AI агенты")
    assert "ai агенты" in out.lower()
    assert "?" in out


@pytest.mark.asyncio
async def test_make_reply_strips_quotes_and_truncates(monkeypatch):
    async def _quoted(prompt, system):
        return '"  Тестовый ответ с переносом\nвторая строка  "'
    monkeypatch.setattr(auto_comment.llm_service, "generate", _quoted)
    out = await auto_comment.make_reply("p", "t")
    assert out.startswith("Тестовый ответ")
    assert "\n" not in out


@pytest.mark.asyncio
async def test_post_pinned_schedules_reply_task(monkeypatch):
    """post_pinned must spawn an asyncio task for the delayed reply."""
    monkeypatch.setattr(auto_comment, "make_comment", AsyncMock(return_value="Какой ваш топ инструмент?"))
    monkeypatch.setattr(auto_comment, "make_reply", AsyncMock(return_value="У меня cursor. А у вас?"))

    posted: dict = {}
    def _fake_post_comment(vid, text):
        posted["cid"] = "thread_42"
        return "thread_42"
    replies: dict = {}
    def _fake_post_reply(parent_id, text):
        replies["parent"] = parent_id
        replies["text"] = text
        return "reply_99"

    class _Pub:
        post_comment = staticmethod(_fake_post_comment)
        post_reply = staticmethod(_fake_post_reply)

    with patch("core.youtube_publisher.youtube_publisher", _Pub):
        cid = await auto_comment.post_pinned(
            "extABC", "AI tools", "script body here",
            reply_delay_s=0, schedule_reply=True,
        )
        # Give the spawned task a chance to run.
        await asyncio.sleep(0.05)

    assert cid == "thread_42"
    assert replies.get("parent") == "thread_42"
    assert "?" in replies.get("text", "")


@pytest.mark.asyncio
async def test_post_pinned_no_reply_when_disabled(monkeypatch):
    monkeypatch.setattr(auto_comment, "make_comment", AsyncMock(return_value="Q?"))
    monkeypatch.setattr(auto_comment, "make_reply", AsyncMock(return_value="ans?"))
    replies: list = []
    class _Pub:
        post_comment = staticmethod(lambda v, t: "thread_1")
        post_reply = staticmethod(lambda p, t: (replies.append((p, t)), "r1")[1])
    with patch("core.youtube_publisher.youtube_publisher", _Pub):
        cid = await auto_comment.post_pinned(
            "extX", "topic", "script", reply_delay_s=0, schedule_reply=False,
        )
        await asyncio.sleep(0.05)
    assert cid == "thread_1"
    assert replies == []  # nothing was posted


@pytest.mark.asyncio
async def test_post_pinned_no_reply_when_top_level_fails(monkeypatch):
    """If the CTA comment itself fails, we must NOT spawn a reply task."""
    monkeypatch.setattr(auto_comment, "make_comment", AsyncMock(return_value="Q?"))
    replied = []
    class _Pub:
        post_comment = staticmethod(lambda v, t: None)
        post_reply = staticmethod(lambda p, t: replied.append((p, t)) or "x")
    with patch("core.youtube_publisher.youtube_publisher", _Pub):
        cid = await auto_comment.post_pinned(
            "ext0", "topic", "script", reply_delay_s=0, schedule_reply=True,
        )
        await asyncio.sleep(0.05)
    assert cid is None
    assert replied == []


@pytest.mark.asyncio
async def test_delayed_reply_swallows_exceptions(monkeypatch):
    """The seeder task is fire-and-forget; an error must not crash."""
    monkeypatch.setattr(auto_comment, "make_reply", AsyncMock(side_effect=RuntimeError("boom")))
    class _Pub:
        post_reply = staticmethod(lambda p, t: "x")
    with patch("core.youtube_publisher.youtube_publisher", _Pub):
        # Should not raise.
        await auto_comment._delayed_reply("parent_x", "Q?", "topic", 0, "extZ")
