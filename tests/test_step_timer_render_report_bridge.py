"""Regression tests for the step_timer → render_report bridge.

Without per-video timings, a perf audit can only show global stage stats
(p50/p95 across all videos). With them, each video row answers "where
did *this specific run* spend time?" — invaluable for diagnosing the
slowdown of a single bad render.

We mock the DB layer at the ``core.step_timer`` call site so the test
runs in milliseconds with no SQLite touch.
"""
from __future__ import annotations

import json
import time

import pytest

from core import step_timer as st


class _FakeVideo:
    def __init__(self):
        self.render_report: str | None = None


class _FakeSession:
    def __init__(self, store: dict):
        self.store = store

    def query(self, model):
        self._model = model
        return self

    def filter(self, _expr):
        return self

    def first(self):
        return self.store.get("video")

    def commit(self):
        self.store["committed"] = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture()
def fake_db(monkeypatch):
    """Replace core.db.db.get_session and core.models.Video with fakes."""
    store = {"video": _FakeVideo(), "committed": False}

    class _FakeDB:
        def get_session(self):
            return _FakeSession(store)

    import core.db as _db_mod
    import core.models as _models_mod

    # Video.id needs to support `Video.id == video_id` without raising;
    # SQLAlchemy normally returns a comparator object. A class attribute
    # that supports __eq__ → returns a truthy sentinel works for our fakes.
    class _FakeVideoCls:
        id = type("Col", (), {"__eq__": lambda self, _other: True})()

    monkeypatch.setattr(_db_mod, "db", _FakeDB())
    monkeypatch.setattr(_models_mod, "Video", _FakeVideoCls)
    return store


def test_step_with_video_id_writes_secs_into_render_report(fake_db, monkeypatch):
    """A ``with step('foo', video_id=42): pass`` block must add ``foo_secs``."""
    # Disable the YAML persistence side of step() to keep the test pure.
    monkeypatch.setattr(st, "_append", lambda r: None)

    with st.step("pipeline.tts", video_id=42):
        time.sleep(0.01)

    rep = json.loads(fake_db["video"].render_report)
    assert "pipeline.tts_secs" in rep
    assert 0.005 < rep["pipeline.tts_secs"] < 1.0


def test_step_without_video_id_does_not_touch_db(fake_db, monkeypatch):
    """Steps that aren't tied to a video must NOT mutate any render_report."""
    monkeypatch.setattr(st, "_append", lambda r: None)

    with st.step("scheduler.tick"):
        pass

    assert fake_db["video"].render_report is None
    assert fake_db["committed"] is False


def test_step_aggregates_repeated_calls(fake_db, monkeypatch):
    """Multiple calls with the same name (e.g. broll_fetch_one per scene)
    must SUM into one ``<name>_secs`` field, not overwrite."""
    monkeypatch.setattr(st, "_append", lambda r: None)

    for _ in range(3):
        with st.step("pipeline.broll_fetch_one", video_id=42):
            time.sleep(0.005)

    rep = json.loads(fake_db["video"].render_report)
    assert "pipeline.broll_fetch_one_secs" in rep
    # 3 × ~5 ms = 15 ms; allow ample slack for scheduler jitter.
    assert 0.010 < rep["pipeline.broll_fetch_one_secs"] < 1.0


def test_step_skips_bridge_when_block_raises(fake_db, monkeypatch):
    """If the wrapped block raises, render_report stays untouched.
    Crashed stages skew percentile math, so we deliberately don't record them."""
    monkeypatch.setattr(st, "_append", lambda r: None)

    with pytest.raises(RuntimeError):
        with st.step("pipeline.tts", video_id=42):
            raise RuntimeError("boom")

    assert fake_db["video"].render_report is None


def test_step_bridge_preserves_existing_report_fields(fake_db, monkeypatch):
    """Existing keys (e.g. music_track, music_ducking_ok) must survive
    when step_timer touches the same row."""
    monkeypatch.setattr(st, "_append", lambda r: None)
    fake_db["video"].render_report = json.dumps({
        "music_track": "epic.mp3",
        "music_ducking_ok": True,
    })

    with st.step("pipeline.tts", video_id=42):
        pass

    rep = json.loads(fake_db["video"].render_report)
    assert rep["music_track"] == "epic.mp3"
    assert rep["music_ducking_ok"] is True
    assert "pipeline.tts_secs" in rep
