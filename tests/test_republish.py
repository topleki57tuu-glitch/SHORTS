"""Tests for republish: log bookkeeping, dud detection, repackage flow."""
import datetime as _dt
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import republish


@pytest.fixture
def isolated_log(tmp_path, monkeypatch):
    monkeypatch.setattr(republish, "LOG_PATH", tmp_path / "republish.yaml")
    return tmp_path


# --------------- log helpers ---------------

def test_already_republished_empty(isolated_log):
    assert republish._already_republished_ids() == set()


def test_record_and_read_republish(isolated_log):
    republish._record_republish(
        original_video_id=7,
        original_external_id="abc",
        new_external_id="def",
        new_title="new v2",
    )
    assert republish._already_republished_ids() == {7}
    d = republish._load_log()
    assert d["entries"][0]["new_external_id"] == "def"


def test_record_republish_caps_to_500(isolated_log):
    in_memory_log = {"entries": []}
    with patch.object(republish, "_load_log", side_effect=lambda: in_memory_log), \
         patch.object(republish, "_save_log", side_effect=lambda data: in_memory_log.update(data)):
        for i in range(550):
            republish._record_republish(
                original_video_id=i, original_external_id=f"o{i}",
                new_external_id=f"n{i}", new_title="x",
            )
        d = republish._load_log()
        assert len(d["entries"]) == 500
        # Newest retained.
        assert d["entries"][-1]["original_video_id"] == 549


def test_stats_reports_recent_window(isolated_log):
    republish._record_republish(
        original_video_id=1, original_external_id="a",
        new_external_id="b", new_title="t",
    )
    # Backdate one entry beyond the 30-day window.
    d = republish._load_log()
    d["entries"][0]["ts"] = int(time.time()) - 60 * 86400
    republish._save_log(d)
    republish._record_republish(
        original_video_id=2, original_external_id="c",
        new_external_id="d", new_title="t2",
    )
    s = republish.stats()
    assert s["total_republished"] == 2
    assert s["last_30_days"] == 1


# --------------- dud selection ---------------

def _patch_videos_query(rows):
    """Patch the SQLAlchemy chain in find_dud_candidates."""
    class _Q:
        def __init__(self, r): self._r = r
        def filter(self, *a, **kw): return self
        def all(self): return self._r
    class _Sess:
        def __init__(self, r): self._r = r
        def query(self, *a, **kw): return _Q(self._r)
        def __enter__(self): return self
        def __exit__(self, *a): return False
    class _DB:
        def __init__(self, r): self._r = r
        def get_session(self): return _Sess(self._r)
    return patch.object(republish, "db", _DB(rows))


def _row(vid_id, topic, views, retention, days_ago=30):
    pub = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days_ago)
    return (vid_id, topic, "script body", "/tmp/video.mp4",
            f"ext_{vid_id}", views, retention, pub)


def test_find_duds_filters_by_views_and_retention(isolated_log):
    rows = [
        _row(1, "good performer", 1000, 80.0),   # winner — skip
        _row(2, "dud A", 5, 20.0),               # dud
        _row(3, "dud B", 0, None),               # dud (null retention)
        _row(4, "mid", 15, 50.0),                # views low → dud (under cap by views OR retention)
    ]
    with _patch_videos_query(rows):
        duds = republish.find_dud_candidates()
    ids = {d["id"] for d in duds}
    assert 1 not in ids   # filtered out
    assert {2, 3, 4}.issubset(ids)


def test_find_duds_skips_already_republished(isolated_log):
    republish._record_republish(
        original_video_id=2, original_external_id="x",
        new_external_id="y", new_title="t",
    )
    rows = [_row(2, "dud", 5, 20.0), _row(3, "dud", 6, 25.0)]
    with _patch_videos_query(rows):
        duds = republish.find_dud_candidates()
    ids = {d["id"] for d in duds}
    assert 2 not in ids
    assert 3 in ids


def test_find_duds_sorted_worst_first(isolated_log):
    rows = [
        _row(1, "a", 25, 30.0),
        _row(2, "b", 0, 10.0),    # worst
        _row(3, "c", 10, 35.0),
    ]
    with _patch_videos_query(rows):
        duds = republish.find_dud_candidates()
    assert duds[0]["id"] == 2


# --------------- pick_new_title ---------------

@pytest.mark.asyncio
async def test_pick_new_title_differs_from_old(monkeypatch):
    async def _meta(topic, script):
        return {"title": "Same Title", "description": "...", "hashtags": []}
    monkeypatch.setattr("core.metadata_generator.generate_metadata", _meta)
    out = await republish._pick_new_title("topic", "script", old_title="Same Title")
    assert out is not None
    assert out.lower() != "same title"
    assert "Same Title" in out  # the nudge wraps it


@pytest.mark.asyncio
async def test_pick_new_title_returns_none_on_failure(monkeypatch):
    async def _err(topic, script):
        raise RuntimeError("llm down")
    monkeypatch.setattr("core.metadata_generator.generate_metadata", _err)
    out = await republish._pick_new_title("t", "s", "old")
    assert out is None


# --------------- republish_eligible_duds gate ---------------

@pytest.mark.asyncio
async def test_eligible_duds_skipped_when_disabled(isolated_log, monkeypatch):
    monkeypatch.setattr(republish.settings, "REPUBLISH_ENABLED", False)
    out = await republish.republish_eligible_duds()
    assert out == []


@pytest.mark.asyncio
async def test_eligible_duds_respects_per_run_cap(isolated_log, monkeypatch):
    monkeypatch.setattr(republish.settings, "REPUBLISH_ENABLED", True)
    rows = [_row(i, f"t{i}", 5, 10.0) for i in (1, 2, 3, 4, 5)]
    calls: list = []
    async def _fake_one(vid):
        calls.append(vid)
        return f"new_{vid}"
    monkeypatch.setattr(republish, "republish_one", _fake_one)
    with _patch_videos_query(rows):
        out = await republish.republish_eligible_duds(max_per_run=2)
    assert len(out) == 2
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_eligible_duds_returns_empty_when_no_candidates(isolated_log, monkeypatch):
    monkeypatch.setattr(republish.settings, "REPUBLISH_ENABLED", True)
    with _patch_videos_query([]):
        out = await republish.republish_eligible_duds()
    assert out == []
