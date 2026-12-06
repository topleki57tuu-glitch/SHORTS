"""Tests for core.step_timer: context manager, decorator, and stats."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from core import step_timer


@pytest.fixture(autouse=True)
def _isolate_log(tmp_path, monkeypatch):
    p = tmp_path / "step_timings.yaml"
    monkeypatch.setattr(step_timer, "LOG_PATH", p)
    yield


def test_step_context_records_duration():
    with step_timer.step("unit.work", video_id="v1"):
        time.sleep(0.01)
    rows = step_timer.load()
    assert len(rows) == 1
    r = rows[0]
    assert r["name"] == "unit.work"
    assert r["video_id"] == "v1"
    assert r["dur_s"] >= 0.01


def test_step_records_even_on_exception():
    with pytest.raises(ValueError):
        with step_timer.step("unit.fail"):
            raise ValueError("boom")
    rows = step_timer.load()
    assert len(rows) == 1
    assert rows[0]["error"] == "ValueError"


def test_timed_decorator_sync():
    @step_timer.timed("unit.sync_fn")
    def add(a, b):
        return a + b

    assert add(2, 3) == 5
    rows = step_timer.load()
    assert any(r["name"] == "unit.sync_fn" for r in rows)


def test_timed_decorator_async():
    @step_timer.timed("unit.async_fn")
    async def aw():
        await asyncio.sleep(0.005)
        return 42

    assert asyncio.run(aw()) == 42
    rows = step_timer.load()
    assert any(r["name"] == "unit.async_fn" for r in rows)


def test_stats_aggregates_per_name():
    for _ in range(3):
        with step_timer.step("agg.a"):
            pass
    with step_timer.step("agg.b"):
        pass
    s = step_timer.stats()
    assert s["agg.a"]["n"] == 3
    assert s["agg.b"]["n"] == 1
    assert "p95" in s["agg.a"]


def test_report_renders_markdown_table():
    with step_timer.step("rep.x"):
        pass
    md = step_timer.report(top=5, since_days=30)
    assert "| Step |" in md
    assert "rep.x" in md


def test_ringbuffer_caps_records(monkeypatch):
    monkeypatch.setattr(step_timer, "MAX_RECORDS", 5)
    for i in range(8):
        with step_timer.step(f"ring.{i}"):
            pass
    rows = step_timer.load()
    assert len(rows) == 5
    # Newest survive; oldest dropped.
    assert rows[-1]["name"] == "ring.7"
    assert rows[0]["name"] == "ring.3"
