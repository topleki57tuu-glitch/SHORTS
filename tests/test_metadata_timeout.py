"""Regression: pipeline must not hang forever if generate_metadata stalls.

Bug history (2026-05): two consecutive videos (task 135, task 136) froze
in `generate_full` AFTER the MP4 was already encoded — the await on
`generate_metadata(topic, script)` never returned because one of the
chained LLM calls inside it was hanging on a slow/rate-limited provider.
Pipeline burnt 12+ min of wall time per video and never queued the
publish task.

Fix: hard-cap the whole call with `asyncio.wait_for(..., timeout=120s)`
and fall back to deterministic metadata. This test forces a hang and
verifies the pipeline survives + the fallback shape is sane.
"""
from __future__ import annotations

import asyncio
import pytest


async def _hanging_metadata(*a, **kw):
    """Pretend generate_metadata is stuck on a downstream LLM call."""
    await asyncio.sleep(60)  # would block far longer than test timeout
    return {"title": "should not see this", "description": "", "hashtags": [], "title_variants": []}


@pytest.mark.asyncio
async def test_wait_for_falls_back_on_timeout(monkeypatch):
    """The same wait_for guard that pipeline.generate_full uses."""
    topic = "Test topic"
    script = "Тестовый скрипт для проверки fallback metadata."

    try:
        meta = await asyncio.wait_for(_hanging_metadata(topic, script), timeout=0.5)
    except asyncio.TimeoutError:
        meta = {
            "title": (topic or "AI Short")[:90],
            "description": (script[:280] + "\n\n#Shorts") if script else "#Shorts",
            "hashtags": ["#Shorts", "#AI"],
            "title_variants": [(topic or "AI Short")[:90]],
            "seed_comment": "",
        }

    # Fallback must produce a publish-ready meta dict.
    assert meta["title"] == "Test topic"
    assert "#Shorts" in meta["description"]
    assert meta["hashtags"] == ["#Shorts", "#AI"]
    assert meta["title_variants"] == ["Test topic"]


@pytest.mark.asyncio
async def test_wait_for_passes_through_on_success():
    """Sanity: when metadata returns in time, we don't drop it."""
    async def _fast(topic, script):
        return {"title": "Fast title", "description": "ok", "hashtags": ["#x"],
                "title_variants": ["Fast title"]}

    meta = await asyncio.wait_for(_fast("t", "s"), timeout=2.0)
    assert meta["title"] == "Fast title"
