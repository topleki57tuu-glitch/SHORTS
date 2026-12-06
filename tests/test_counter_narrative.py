"""Tests for counter_narrative topic source."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import counter_narrative as cn


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(cn, "POOL_PATH", tmp_path / "pool.yaml")
    monkeypatch.setattr(cn, "SEEN_PATH", tmp_path / "seen.yaml")
    return tmp_path


# --------------- pool / seen ---------------

def test_pool_auto_seeded(isolated):
    pool = cn._load_pool()
    assert pool
    assert all(isinstance(t, str) and t for t in pool)
    assert cn.POOL_PATH.exists()


def test_seen_empty_by_default(isolated):
    assert cn._load_seen() == set()


def test_record_seen_dedupes(isolated):
    cn._record_seen("X")
    cn._record_seen("X")
    cn._record_seen("Y")
    assert cn._load_seen() == {"X", "Y"}


def test_stats_reports_counts(isolated):
    pool_size = len(cn._load_pool())
    cn._record_seen(cn._load_pool()[0])
    s = cn.stats()
    assert s["pool_size"] == pool_size
    assert s["consumed"] == 1
    assert s["remaining"] == pool_size - 1


# --------------- generate_counter ---------------

@pytest.mark.asyncio
async def test_generate_counter_parses_llm_json(monkeypatch):
    payload = (
        '{"counter_thesis": "На самом деле наоборот.",'
        ' "key_arguments": ["arg one", "arg two", "arg three"],'
        ' "hook_topic": "Все говорят X, но факт обратный"}'
    )
    class _M:
        @staticmethod
        async def generate(p, s):
            return payload
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    out = await cn.generate_counter("Все думают X")
    assert out
    assert out["counter_thesis"].startswith("На самом деле")
    assert len(out["key_arguments"]) == 3
    assert out["hook_topic"]


@pytest.mark.asyncio
async def test_generate_counter_returns_none_on_partial_json(monkeypatch):
    """Missing key_arguments or hook_topic must be a soft-fail."""
    class _M:
        @staticmethod
        async def generate(p, s):
            return '{"counter_thesis": "ok"}'
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    assert await cn.generate_counter("X") is None


@pytest.mark.asyncio
async def test_generate_counter_returns_none_on_few_arguments(monkeypatch):
    class _M:
        @staticmethod
        async def generate(p, s):
            return '{"counter_thesis": "ok", "key_arguments": ["only one"], "hook_topic": "h"}'
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    assert await cn.generate_counter("X") is None


@pytest.mark.asyncio
async def test_generate_counter_swallows_llm_error(monkeypatch):
    class _M:
        @staticmethod
        async def generate(p, s):
            raise RuntimeError("llm down")
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    assert await cn.generate_counter("X") is None


@pytest.mark.asyncio
async def test_generate_counter_empty_topic_returns_none():
    assert await cn.generate_counter("") is None
    assert await cn.generate_counter("   ") is None


# --------------- consume ---------------

@pytest.mark.asyncio
async def test_consume_disabled_returns_none(isolated, monkeypatch):
    monkeypatch.setattr(cn.settings, "COUNTER_NARRATIVE_ENABLED", False)
    assert await cn.consume() is None


@pytest.mark.asyncio
async def test_consume_returns_topic_config(isolated, monkeypatch):
    monkeypatch.setattr(cn.settings, "COUNTER_NARRATIVE_ENABLED", True)
    monkeypatch.setattr(cn, "generate_counter", AsyncMock(return_value={
        "mainstream": "M",
        "counter_thesis": "C",
        "key_arguments": ["a1", "a2"],
        "hook_topic": "Все говорят X, но Y",
    }))
    cfg = await cn.consume()
    assert cfg
    assert cfg["topic"] == "Все говорят X, но Y"
    assert cfg["hook_style"] == "shock"
    assert cfg["cta_type"] == "comment"
    # Mainstream take recorded as seen.
    assert cn._load_seen()


@pytest.mark.asyncio
async def test_consume_no_record_when_llm_fails(isolated, monkeypatch):
    monkeypatch.setattr(cn.settings, "COUNTER_NARRATIVE_ENABLED", True)
    monkeypatch.setattr(cn, "generate_counter", AsyncMock(return_value=None))
    cfg = await cn.consume()
    assert cfg is None
    assert cn._load_seen() == set()


@pytest.mark.asyncio
async def test_consume_returns_none_when_pool_exhausted(isolated, monkeypatch):
    monkeypatch.setattr(cn.settings, "COUNTER_NARRATIVE_ENABLED", True)
    # Mark every pool item as seen.
    for take in cn._load_pool():
        cn._record_seen(take)
    monkeypatch.setattr(cn, "generate_counter",
                        AsyncMock(side_effect=AssertionError("must not be called")))
    assert await cn.consume() is None


@pytest.mark.asyncio
async def test_consume_skips_seen_takes(isolated, monkeypatch):
    monkeypatch.setattr(cn.settings, "COUNTER_NARRATIVE_ENABLED", True)
    pool = cn._load_pool()
    # Mark all but one as seen.
    for t in pool[:-1]:
        cn._record_seen(t)
    fresh_take = pool[-1]
    seen_at_call: dict = {}
    async def _fake(take):
        seen_at_call["take"] = take
        return {"mainstream": take, "counter_thesis": "c",
                "key_arguments": ["a", "b"], "hook_topic": "h"}
    monkeypatch.setattr(cn, "generate_counter", _fake)
    cfg = await cn.consume()
    assert cfg
    assert seen_at_call["take"] == fresh_take
