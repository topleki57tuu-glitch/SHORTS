"""Tests for the multi-source research synthesis layer."""
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import research


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "CACHE_PATH", tmp_path / "research.yaml")
    return tmp_path


# --------------- topic key + cache ---------------

def test_topic_key_normalises_whitespace_and_case():
    a = research._topic_key("AI агенты")
    b = research._topic_key("  ai  агенты  ")
    c = research._topic_key("AI АГЕНТЫ")
    assert a == b == c


def test_topic_key_differs_for_different_topics():
    assert research._topic_key("a") != research._topic_key("b")


def test_load_cache_returns_empty_default(isolated_cache):
    assert research._load_cache() == {"by_topic": {}}


# --------------- keyword filtering ---------------

def test_topic_keywords_drops_short_and_stopwords():
    kws = research._topic_keywords("Что такое RAG системы и как они работают")
    assert "что" not in kws
    assert "как" not in kws
    # Useful tokens preserved.
    assert any("rag" in k or "систем" in k for k in kws)


def test_filter_by_keywords_keeps_matching_items():
    items = [
        {"title": "Новый GPT-5 анонсирован", "snippet": ""},
        {"title": "Random tech news", "snippet": ""},
        {"title": "OpenAI о GPT", "snippet": ""},
    ]
    out = research._filter_by_keywords(items, "GPT новости", limit=5)
    assert len(out) == 2
    assert all("gpt" in i["title"].lower() for i in out)


def test_filter_by_keywords_empty_topic_returns_first_n():
    items = [{"title": str(i), "snippet": ""} for i in range(10)]
    out = research._filter_by_keywords(items, "", limit=3)
    assert len(out) == 3


# --------------- summarize_to_facts ---------------

@pytest.mark.asyncio
async def test_summarize_returns_empty_when_no_snippets():
    out = await research._summarize_to_facts("topic", [])
    assert out == []


@pytest.mark.asyncio
async def test_summarize_parses_llm_json(monkeypatch):
    async def _fake_gen(prompt, system):
        return '{"facts": ["GPT-4 вышел в марте 2023.", "Claude 3 — Anthropic.", "x"]}'
    class _Mock: pass
    _Mock.generate = _fake_gen
    monkeypatch.setattr("core.llm_service.llm_service", _Mock)
    snippets = [{"title": "t", "snippet": "s"}]
    out = await research._summarize_to_facts("AI", snippets)
    # Filter dropped 1-char "x" but kept the two real facts.
    assert "GPT-4 вышел в марте 2023." in out
    assert any("Claude" in f for f in out)


@pytest.mark.asyncio
async def test_summarize_swallows_llm_failure(monkeypatch):
    async def _err(prompt, system):
        raise RuntimeError("llm down")
    class _Mock: pass
    _Mock.generate = _err
    monkeypatch.setattr("core.llm_service.llm_service", _Mock)
    out = await research._summarize_to_facts("AI", [{"title": "x", "snippet": "y"}])
    assert out == []


# --------------- gather_for_topic ---------------

@pytest.mark.asyncio
async def test_gather_returns_cached_within_ttl(isolated_cache):
    research._save_cache({
        "by_topic": {
            research._topic_key("AI"): {
                "topic": "AI",
                "facts": ["cached fact 1"],
                "sources": [{"title": "src", "url": "http://x"}],
                "fetched_at": int(time.time()),
            }
        }
    })
    out = await research.gather_for_topic("AI")
    assert out["facts"] == ["cached fact 1"]


@pytest.mark.asyncio
async def test_gather_force_refetches(isolated_cache, monkeypatch):
    research._save_cache({
        "by_topic": {
            research._topic_key("AI"): {
                "facts": ["old"], "sources": [],
                "fetched_at": int(time.time()),
            }
        }
    })
    monkeypatch.setattr(research, "_wiki_summary", lambda t: None)
    monkeypatch.setattr(research, "_news_snippets", lambda t: [])
    monkeypatch.setattr(research, "_summarize_to_facts",
                        AsyncMock(return_value=["fresh fact"]))
    out = await research.gather_for_topic("AI", force=True)
    assert out["facts"] == ["fresh fact"]


@pytest.mark.asyncio
async def test_gather_empty_topic_short_circuits():
    out = await research.gather_for_topic("")
    assert out == {"facts": [], "sources": []}


@pytest.mark.asyncio
async def test_gather_persists_results(isolated_cache, monkeypatch):
    monkeypatch.setattr(research, "_wiki_summary",
                        lambda t: {"title": "T", "url": "u",
                                   "snippet": "snip", "source": "wiki"})
    monkeypatch.setattr(research, "_news_snippets", lambda t: [])
    monkeypatch.setattr(research, "_summarize_to_facts",
                        AsyncMock(return_value=["fact A", "fact B"]))
    out = await research.gather_for_topic("Topic X")
    assert out["facts"] == ["fact A", "fact B"]
    # Disk cache populated.
    cache = research._load_cache()
    rec = cache["by_topic"][research._topic_key("Topic X")]
    assert rec["facts"] == ["fact A", "fact B"]


# --------------- prompt_fragment ---------------

@pytest.mark.asyncio
async def test_prompt_fragment_disabled(isolated_cache, monkeypatch):
    monkeypatch.setattr(research.settings, "RESEARCH_ENABLED", False)
    out = await research.prompt_fragment("AI")
    assert out == ""


@pytest.mark.asyncio
async def test_prompt_fragment_empty_when_no_facts(isolated_cache, monkeypatch):
    monkeypatch.setattr(research.settings, "RESEARCH_ENABLED", True)
    monkeypatch.setattr(research, "gather_for_topic",
                        AsyncMock(return_value={"facts": [], "sources": []}))
    assert await research.prompt_fragment("X") == ""


@pytest.mark.asyncio
async def test_prompt_fragment_includes_facts(isolated_cache, monkeypatch):
    monkeypatch.setattr(research.settings, "RESEARCH_ENABLED", True)
    monkeypatch.setattr(research, "gather_for_topic",
                        AsyncMock(return_value={"facts": ["GPT-4 вышел в 2023.",
                                                          "Claude от Anthropic."],
                                                "sources": []}))
    out = await research.prompt_fragment("AI")
    assert "FACTS YOU CAN CITE" in out
    assert "GPT-4 вышел в 2023." in out
    assert "Claude от Anthropic." in out
    # Must explicitly forbid invention.
    assert "выдумывать" in out.lower()
