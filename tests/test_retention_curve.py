"""Tests for retention_curve drop-zone detection + prompt fragment."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from core import retention_curve as rc


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "CACHE_PATH", tmp_path / "rc.yaml")
    return tmp_path


# --------------- find_drop_zones ---------------

def test_drop_zones_empty_curve():
    assert rc.find_drop_zones([]) == []


def test_drop_zones_short_curve():
    assert rc.find_drop_zones([1.0, 0.9, 0.8]) == []  # too few buckets


def test_drop_zones_no_drops_in_smooth_curve():
    curve = [1.0 - i * 0.005 for i in range(100)]   # gradual 50% over the whole video
    zones = rc.find_drop_zones(curve, threshold=0.20)
    assert zones == []


def test_drop_zones_detects_single_cliff():
    curve = [1.0] * 20 + [0.4] * 80   # 60% drop at bucket 20
    zones = rc.find_drop_zones(curve, threshold=0.20, duration_s=100.0)
    assert len(zones) == 1
    z = zones[0]
    assert z["start_s"] == pytest.approx(20.0, abs=1.0)
    assert z["drop_pct"] == pytest.approx(60.0, abs=1.0)


def test_drop_zones_coalesces_adjacent_drops():
    """Two consecutive bucket-drops should fuse into ONE zone."""
    curve = [1.0] * 10 + [0.7, 0.5] + [0.5] * 88  # buckets 10 and 11 both fall >20%
    zones = rc.find_drop_zones(curve, threshold=0.20, duration_s=100.0)
    assert len(zones) == 1
    assert zones[0]["end_s"] > zones[0]["start_s"]


def test_drop_zones_detects_multiple_separate_cliffs():
    curve = [1.0] * 10 + [0.5] * 5 + [0.5] * 30 + [0.2] * 55
    zones = rc.find_drop_zones(curve, threshold=0.20, duration_s=100.0)
    assert len(zones) >= 2


def test_drop_zones_skips_zero_baseline():
    """If everyone already left, downstream drops shouldn't be flagged."""
    curve = [0.0] * 50 + [0.0] * 50
    assert rc.find_drop_zones(curve) == []


# --------------- prompt fragment ---------------

def test_prompt_fragment_empty_when_no_zones(isolated_cache, monkeypatch):
    # No cache + force aggregate to return nothing.
    monkeypatch.setattr(rc, "aggregate_recent_zones",
                        lambda *a, **kw: {"common_zones": [], "samples": 0,
                                          "fetched_at": int(time.time())})
    assert rc.dangerzones_prompt_fragment() == ""


def test_prompt_fragment_disabled_via_settings(isolated_cache, monkeypatch):
    monkeypatch.setattr(rc.settings, "RETENTION_AUTOFIX_ENABLED", False)
    rc._save_cache({
        "zones": {"common_zones": [(8, 13, 4)], "samples": 5,
                  "fetched_at": int(time.time())},
        "curves": {},
    })
    assert rc.dangerzones_prompt_fragment() == ""


def test_prompt_fragment_includes_top_zones(isolated_cache, monkeypatch):
    monkeypatch.setattr(rc.settings, "RETENTION_AUTOFIX_ENABLED", True)
    rc._save_cache({
        "zones": {
            "common_zones": [(8, 13, 4), (22, 27, 3), (34, 39, 2)],
            "samples": 7,
            "fetched_at": int(time.time()),
        },
        "curves": {},
    })
    out = rc.dangerzones_prompt_fragment()
    assert "DANGER ZONES" in out
    assert "8-13" in out
    assert "22-27" in out
    assert "повторилось в 4" in out
    # Shouldn't suggest waffling — must contain "клиффхэнгер" tactic.
    assert "клиффхэнгер" in out.lower()


def test_prompt_fragment_refreshes_when_stale(isolated_cache, monkeypatch):
    """Stale cache (older than TTL) must trigger an aggregate refresh."""
    rc._save_cache({
        "zones": {"common_zones": [(5, 10, 2)], "samples": 3,
                  "fetched_at": int(time.time()) - 10 * 3600},
        "curves": {},
    })
    refreshed: list = []
    def _agg(*a, **kw):
        refreshed.append(True)
        return {"common_zones": [(15, 20, 5)], "samples": 5,
                "fetched_at": int(time.time())}
    monkeypatch.setattr(rc, "aggregate_recent_zones", _agg)
    out = rc.dangerzones_prompt_fragment()
    assert refreshed  # refresh was called
    assert "15-20" in out


# --------------- cache + fetch ---------------

def test_load_cache_returns_defaults_when_missing(isolated_cache):
    d = rc._load_cache()
    assert d == {"curves": {}, "zones": {}, "fetched_at": 0}


def test_fetch_curve_returns_cached_within_24h(isolated_cache):
    rc._save_cache({
        "curves": {"vid1": {"buckets": [1.0, 0.9, 0.8],
                            "fetched_at": int(time.time())}},
        "zones": {},
    })
    # Even though analytics module isn't reachable, cached value should win.
    out = rc.fetch_curve("vid1")
    assert out == [1.0, 0.9, 0.8]


# --------------- cold-start aggregate ---------------
#
# These pin the fallback added to ``aggregate_recent_zones``: a young
# channel where NO video crosses the 100-view threshold must still
# produce *some* danger-zone signal, otherwise the LLM never gets
# channel-specific retention hints during the exact phase that needs
# them most (the cold-start phase).

class _FakeRow:
    """SQLAlchemy row tuple stand-in: indexable + has named attrs."""
    def __init__(self, external_id, views):
        self.external_id = external_id
        self.views = views
        self._t = (external_id, views)
    def __getitem__(self, i): return self._t[i]


def _install_fake_db(monkeypatch, video_rows):
    """Install a fake ``db.get_session`` that returns a query with
    ``.filter().filter().filter().order_by().limit().all()`` chain."""
    class _Q:
        def __init__(self, rows): self._rows = rows
        def filter(self, *a, **kw):
            # Inspect SQLAlchemy filter expression for views threshold.
            new_rows = self._rows
            for expr in a:
                try:
                    # The threshold filter is .views >= N; extract the
                    # right operand if possible. Best-effort: in the
                    # actual call chain it's always the third filter()
                    # invocation, so just trust the cascade tests to
                    # exercise behaviour via the *count* of calls.
                    right = getattr(expr, "right", None)
                    val = getattr(right, "value", None)
                    if val is not None and isinstance(val, int):
                        new_rows = [r for r in new_rows if r.views >= val]
                except Exception:
                    pass
            return _Q(new_rows)
        def order_by(self, *a, **kw): return self
        def limit(self, n):
            self._rows = list(self._rows)[:n]
            return self
        def all(self): return list(self._rows)

    class _S:
        def query(self, *a, **kw): return _Q(list(video_rows))
        def __enter__(self): return self
        def __exit__(self, *a): return False

    from contextlib import contextmanager
    @contextmanager
    def _gs(): yield _S()

    import core.db as db_mod
    monkeypatch.setattr(db_mod.db, "get_session", _gs)


def test_aggregate_cold_start_picks_low_view_videos(isolated_cache, monkeypatch):
    """No video crosses 100 views (the default MIN_VIEWS_FOR_CURVE),
    but each has a real curve. The aggregator must still produce a
    zones result instead of returning empty."""
    # Three videos, all under threshold but with > 0 views.
    rows = [_FakeRow("v1", 7), _FakeRow("v2", 5), _FakeRow("v3", 3)]
    _install_fake_db(monkeypatch, rows)

    # Each video has the same drop at bucket ~30 → a real common zone.
    cliff_curve = [1.0] * 30 + [0.4] * 70
    monkeypatch.setattr(rc, "fetch_curve", lambda eid, *a, **kw: cliff_curve)

    out = rc.aggregate_recent_zones(top_n=10, min_views=100)
    assert out["samples"] == 3
    assert out["common_zones"], "cold-start must produce at least one zone"


def test_aggregate_returns_empty_only_when_zero_videos(isolated_cache, monkeypatch):
    """The OTHER cold-start branch: literally no published videos at
    all. Then we must still return cleanly (not crash) with empty zones."""
    _install_fake_db(monkeypatch, [])
    out = rc.aggregate_recent_zones(top_n=10, min_views=100)
    assert out["samples"] == 0
    assert out["common_zones"] == []


def test_aggregate_prefers_high_view_threshold_when_available(
        isolated_cache, monkeypatch):
    """Mature channel: at least one video crosses the threshold. The
    fallback path must NOT activate — high-view videos give cleaner
    signal and we don't want to dilute them with noisy low-view ones."""
    rows = [
        _FakeRow("hi1", 500),
        _FakeRow("hi2", 200),
        _FakeRow("lo1", 10),  # would be picked only if fallback engages
    ]
    _install_fake_db(monkeypatch, rows)

    fetched_eids: list = []
    def _fetch(eid, *a, **kw):
        fetched_eids.append(eid)
        return [1.0] * 30 + [0.4] * 70
    monkeypatch.setattr(rc, "fetch_curve", _fetch)

    rc.aggregate_recent_zones(top_n=10, min_views=100)
    # Only the high-view videos should have been queried for curves.
    assert "lo1" not in fetched_eids
    assert set(fetched_eids).issubset({"hi1", "hi2"})
