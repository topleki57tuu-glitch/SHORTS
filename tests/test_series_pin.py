"""Unit tests for core.series_pin (CG)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import series_pin as sp  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "LOG_PATH", tmp_path / "pin.yaml")
    yield


def test_idempotency_marker():
    sp._mark_posted("EXT123", "next_to_3", "cmt_abc")
    assert sp._is_posted("EXT123", "next_to_3")
    assert not sp._is_posted("EXT123", "prev_pointer")


def test_post_skips_when_no_series_id():
    out = sp.post_series_pointers(
        series_id="", current_n=2, current_external_id="EXT1",
    )
    assert out == {"next_on_prev": None, "prev_on_current": None}


def test_post_skips_when_first_episode():
    # current_n=0 → no prev episode exists; pointer system must no-op.
    out = sp.post_series_pointers(
        series_id="s1", current_n=0, current_external_id="EXT1",
    )
    assert out == {"next_on_prev": None, "prev_on_current": None}


def test_post_skips_when_no_external_id():
    out = sp.post_series_pointers(
        series_id="s1", current_n=2, current_external_id="",
    )
    assert out == {"next_on_prev": None, "prev_on_current": None}


def test_post_with_stubbed_snapshot_and_publisher(monkeypatch):
    # Stub series.snapshot to return a prev ep with video_id=99.
    import core.series as series
    monkeypatch.setattr(
        series, "snapshot",
        lambda: {"series": {"s1": {"episodes": [
            {"n": 1, "video_id": 99}, {"n": 2, "video_id": 100},
        ]}}},
    )
    # Stub DB query to map video_id=99 → external_id "PREV_EXT".
    class _V:
        external_id = "PREV_EXT"

    class _Q:
        def filter(self, *a, **k): return self
        def first(self): return _V()

    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *a): return _Q()

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    # Stub publisher.
    posted: list[tuple[str, str]] = []

    class _Pub:
        def post_comment(self, vid, text):
            posted.append((vid, text))
            return f"CID_{len(posted)}"

    import core.youtube_publisher
    monkeypatch.setattr(
        core.youtube_publisher, "youtube_publisher", _Pub(),
    )
    out = sp.post_series_pointers(
        series_id="s1", current_n=2, current_external_id="CUR_EXT",
    )
    assert out["next_on_prev"] is not None
    assert out["prev_on_current"] is not None
    assert len(posted) == 2
    # Idempotent on re-run.
    out2 = sp.post_series_pointers(
        series_id="s1", current_n=2, current_external_id="CUR_EXT",
    )
    assert out2 == {"next_on_prev": None, "prev_on_current": None}
    assert len(posted) == 2  # no second posting
