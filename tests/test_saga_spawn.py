"""Tests for saga spawn-from-viral-hit logic in series_perf."""
import datetime as _dt
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import series, series_perf


@pytest.fixture
def isolated_series(tmp_path, monkeypatch):
    monkeypatch.setattr(series, "SERIES_PATH", tmp_path / "series.yaml")
    return tmp_path


def _fake_row(vid_id, topic, views, retention, days_ago=1):
    pub = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days_ago)
    return (vid_id, topic, views, retention, pub)


def _patch_db_rows(rows):
    """Patch the SQLAlchemy chain inside find_viral_hit_seed to return rows."""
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
    return patch.object(series_perf, "db", _DB(rows))


def test_used_seeds_empty_by_default(isolated_series):
    assert series_perf._used_seed_ids() == set()


def test_record_and_read_seed(isolated_series):
    series_perf._record_seed(42)
    series_perf._record_seed(99)
    assert series_perf._used_seed_ids() == {42, 99}


def test_record_seed_dedup(isolated_series):
    series_perf._record_seed(7)
    series_perf._record_seed(7)
    assert series_perf._used_seed_ids() == {7}


def test_find_viral_hit_returns_none_when_no_rows(isolated_series):
    with _patch_db_rows([]):
        assert series_perf.find_viral_hit_seed() is None


def test_find_viral_hit_picks_highest_retention(isolated_series):
    rows = [
        _fake_row(1, "Topic A", 600, 65.0),
        _fake_row(2, "Topic B (winner)", 700, 80.0),
        _fake_row(3, "Topic C", 5000, 62.0),
    ]
    with _patch_db_rows(rows):
        seed = series_perf.find_viral_hit_seed()
    assert seed == (2, "Topic B (winner)")


def test_find_viral_hit_skips_used_seeds(isolated_series):
    series_perf._record_seed(2)
    rows = [
        _fake_row(1, "Topic A", 600, 65.0),
        _fake_row(2, "Topic B", 700, 80.0),  # already seeded → skip
    ]
    with _patch_db_rows(rows):
        seed = series_perf.find_viral_hit_seed()
    assert seed == (1, "Topic A")


def test_find_viral_hit_skips_empty_topic(isolated_series):
    rows = [_fake_row(1, "", 1000, 90.0)]  # blank topic shouldn't seed
    with _patch_db_rows(rows):
        assert series_perf.find_viral_hit_seed() is None


@pytest.mark.asyncio
async def test_spawn_saga_skipped_when_active_series_has_queued_eps(isolated_series):
    # Active series with queued episodes → must not spawn.
    series._save({
        "active_series": "abc",
        "series": {
            "abc": {
                "theme": "X",
                "episodes": [{"n": 1, "topic": "ep1", "status": "queued", "video_id": None}],
            }
        },
    })
    with _patch_db_rows([_fake_row(1, "Topic A", 600, 65.0)]):
        out = await series_perf.maybe_spawn_saga_from_hit()
    assert out is None


@pytest.mark.asyncio
async def test_spawn_saga_no_viral_hit_returns_none(isolated_series):
    with _patch_db_rows([]):
        out = await series_perf.maybe_spawn_saga_from_hit()
    assert out is None


@pytest.mark.asyncio
async def test_spawn_saga_records_seed_on_success(isolated_series, monkeypatch):
    rows = [_fake_row(11, "Why GPT hallucinates", 800, 72.0)]
    async def _fake_plan(theme, n=6):
        return "why-gpt-hallucinates"
    monkeypatch.setattr(series, "plan_series", _fake_plan)
    with _patch_db_rows(rows):
        out = await series_perf.maybe_spawn_saga_from_hit()
    assert out == "why-gpt-hallucinates"
    assert 11 in series_perf._used_seed_ids()


@pytest.mark.asyncio
async def test_spawn_saga_no_record_when_planner_fails(isolated_series, monkeypatch):
    rows = [_fake_row(12, "Topic X", 800, 72.0)]
    async def _fail_plan(theme, n=6):
        return None
    monkeypatch.setattr(series, "plan_series", _fail_plan)
    with _patch_db_rows(rows):
        out = await series_perf.maybe_spawn_saga_from_hit()
    assert out is None
    assert 12 not in series_perf._used_seed_ids()
