"""
Regression: publish_video must NOT re-upload a video that already has
``external_id`` set.

Real-world incident (2026-05-24): a transient YouTube quota error
caused task 196 to retry. The retry succeeded — but the FIRST attempt
had ALSO succeeded (just timed out before saving its state). Result:
two identical public videos on the channel from a single DB record.
The fix in ``pipeline.py`` adds an idempotency guard at the top of
``publish_video`` that short-circuits when ``video.external_id`` is
already set.
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from core.models import Video, VideoStatus, Task
from core.pipeline import Pipeline


def _make_video(*, external_id: str | None, status: VideoStatus) -> Video:
    v = Video(
        id=999,
        topic="test topic",
        format_type="educational",
        video_path="/tmp/fake.mp4",
        external_id=external_id,
        status=status,
    )
    return v


def _make_task() -> Task:
    return Task(
        id=42, task_type="publish", status="in_progress", video_id=999,
    )


def test_publish_skips_when_external_id_already_set(monkeypatch):
    """The guard MUST fire BEFORE any of the heavy steps (quality
    gate, audio validate, thumbnail render, YouTube upload). We verify
    by patching ``qg_validate`` to raise — if the guard works, that
    function never runs and the test passes."""
    pl = Pipeline()
    video = _make_video(external_id="abc123XYZ", status=VideoStatus.COMPLETED)
    task = _make_task()

    session = MagicMock()
    session.query.return_value.get.return_value = video
    session.commit = MagicMock()

    def boom(*a, **kw):
        raise AssertionError(
            "qg_validate should NOT be called — idempotency guard must short-circuit"
        )
    monkeypatch.setattr("core.pipeline.qg_validate", boom)

    asyncio.run(pl.publish_video(task, session))

    # Guard must also reconcile the DB status to PUBLISHED.
    assert video.status == VideoStatus.PUBLISHED
    assert video.published_at is not None
    # external_id MUST stay the same (we don't re-upload).
    assert video.external_id == "abc123XYZ"


def test_publish_proceeds_when_no_external_id(monkeypatch):
    """Negative control — when external_id is None, the guard MUST NOT
    fire and the normal pipeline path takes over (we stop it at the
    quality gate to keep this unit-test light)."""
    pl = Pipeline()
    video = _make_video(external_id=None, status=VideoStatus.COMPLETED)
    task = _make_task()

    session = MagicMock()
    session.query.return_value.get.return_value = video
    session.commit = MagicMock()

    seen = {"called": False}

    def fake_qg(path):
        seen["called"] = True
        # Force the function to abort here so we don't run the rest of
        # the pipeline (which needs a real video file).
        return (False, "test-stop")
    monkeypatch.setattr("core.pipeline.qg_validate", fake_qg)
    # Quarantine helpers may try to import — stub them.
    import sys, types
    qg_stub = types.ModuleType("core.quality_gate")
    qg_stub.quarantine = lambda *a, **kw: None
    qg_stub.record_rejection = lambda *a, **kw: None
    qg_stub.record_pass = lambda *a, **kw: None
    sys.modules["core.quality_gate"] = qg_stub

    with pytest.raises(RuntimeError, match="QG rejected"):
        asyncio.run(pl.publish_video(task, session))
    assert seen["called"], "qg_validate must run when external_id is unset"
