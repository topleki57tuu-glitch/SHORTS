"""Tests for script_judge: scoring + regenerate-on-weak loop."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import script_judge


# --------------- score_script ---------------

@pytest.mark.asyncio
async def test_score_empty_script_returns_empty():
    assert await script_judge.score_script("") == {}
    assert await script_judge.score_script("   ") == {}


@pytest.mark.asyncio
async def test_score_parses_full_json(monkeypatch):
    payload = (
        '{"hook": 5, "specificity": 4, "cta": 3, "coherence": 4,'
        ' "weakest": "cta", "reason": "слабый призыв в финале"}'
    )
    class _M:
        @staticmethod
        async def generate(p, s): return payload
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    out = await script_judge.score_script("Какой-то осмысленный сценарий", "AI агенты")
    assert out["hook"] == 5
    assert out["specificity"] == 4
    assert out["cta"] == 3
    assert out["coherence"] == 4
    assert out["overall"] == 4.0
    assert out["weakest"] == "cta"


@pytest.mark.asyncio
async def test_score_clamps_to_1_5_range(monkeypatch):
    payload = '{"hook": 9, "specificity": 0, "cta": -3, "coherence": 4}'
    class _M:
        @staticmethod
        async def generate(p, s): return payload
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    # specificity=0 and cta=-3 leave 'all axes nonzero' check failing → empty.
    out = await script_judge.score_script("script", "topic")
    assert out == {}


@pytest.mark.asyncio
async def test_score_returns_empty_on_missing_axis(monkeypatch):
    payload = '{"hook": 4, "specificity": 4, "cta": 4}'  # no coherence
    class _M:
        @staticmethod
        async def generate(p, s): return payload
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    assert await script_judge.score_script("s", "t") == {}


@pytest.mark.asyncio
async def test_score_swallows_llm_error(monkeypatch):
    class _M:
        @staticmethod
        async def generate(p, s): raise RuntimeError("api down")
    monkeypatch.setattr("core.llm_service.llm_service", _M)
    assert await script_judge.score_script("s", "t") == {}


# --------------- judge_or_regenerate ---------------

@pytest.mark.asyncio
async def test_disabled_judge_returns_first_generation(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", False)
    calls = []
    async def _gen():
        calls.append(1)
        return "first"
    out = await script_judge.judge_or_regenerate(_gen, "topic")
    assert out == "first"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_returns_first_when_above_threshold(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", True)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_THRESHOLD", 3.5)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_MAX_RETRIES", 2)

    async def _gen(): return "good script"
    async def _score(script, topic=""):
        return {"hook": 5, "specificity": 4, "cta": 4, "coherence": 4, "overall": 4.25,
                "weakest": "x", "reason": "y"}
    monkeypatch.setattr(script_judge, "score_script", _score)

    calls: list = []
    async def _counted_gen():
        calls.append(1)
        return await _gen()
    out = await script_judge.judge_or_regenerate(_counted_gen, "topic")
    assert out == "good script"
    assert len(calls) == 1   # no retries needed


@pytest.mark.asyncio
async def test_regenerates_when_below_threshold_and_keeps_best(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", True)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_THRESHOLD", 4.0)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_MAX_RETRIES", 2)

    attempts: list = []
    async def _gen():
        attempts.append(1)
        return f"script_attempt_{len(attempts)}"
    # Each attempt scores progressively higher; none crosses threshold.
    score_seq = [
        {"overall": 2.5, "weakest": "hook", "reason": "weak"},
        {"overall": 3.0, "weakest": "cta", "reason": "ok-ish"},
        {"overall": 3.5, "weakest": "specificity", "reason": "decent"},
    ]
    score_idx = {"i": 0}
    async def _score(script, topic=""):
        out = score_seq[score_idx["i"]]
        score_idx["i"] += 1
        return out
    monkeypatch.setattr(script_judge, "score_script", _score)
    out = await script_judge.judge_or_regenerate(_gen, "topic")
    # Best was the 3rd attempt with 3.5
    assert out == "script_attempt_3"
    assert len(attempts) == 3   # tried all retries since threshold never met


@pytest.mark.asyncio
async def test_stops_early_on_first_passing_score(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", True)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_THRESHOLD", 3.5)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_MAX_RETRIES", 5)

    attempts: list = []
    async def _gen():
        attempts.append(1)
        return f"s{len(attempts)}"
    seq = [{"overall": 2.0}, {"overall": 4.5}]
    idx = {"i": 0}
    async def _score(script, topic=""):
        out = seq[idx["i"]]
        idx["i"] += 1
        return out
    monkeypatch.setattr(script_judge, "score_script", _score)
    out = await script_judge.judge_or_regenerate(_gen, "topic")
    assert out == "s2"   # early-exit on the first passing score
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_falls_back_when_every_generation_fails(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", True)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_MAX_RETRIES", 1)
    calls: list = []
    async def _gen():
        calls.append(1)
        if len(calls) <= 2:
            raise RuntimeError("llm down")
        return "finally"
    async def _score(s, topic=""): return {"overall": 4.0}
    monkeypatch.setattr(script_judge, "score_script", _score)
    out = await script_judge.judge_or_regenerate(_gen, "topic")
    # First two raised; in the loop both attempts produced no script. After
    # the loop a final fallback call is made — that's the third attempt.
    assert out == "finally"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_zero_retries_does_not_loop(monkeypatch):
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_ENABLED", True)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_THRESHOLD", 5.0)
    monkeypatch.setattr(script_judge.settings, "SCRIPT_JUDGE_MAX_RETRIES", 0)
    calls: list = []
    async def _gen():
        calls.append(1)
        return "only"
    async def _score(s, topic=""): return {"overall": 1.0}
    monkeypatch.setattr(script_judge, "score_script", _score)
    out = await script_judge.judge_or_regenerate(_gen, "topic")
    assert out == "only"
    assert len(calls) == 1
