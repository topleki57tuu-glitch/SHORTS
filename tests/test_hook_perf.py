"""Smoke tests for core.hook_perf and core.hook_formulas."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hook_formulas, hook_perf  # noqa: E402


def test_pick_formula_returns_valid():
    f = hook_formulas.pick_formula()
    assert f in hook_formulas.FORMULAS


def test_pick_formula_deterministic_on_seed():
    """Same seed → same pick (sanity for Random API usage)."""
    import random
    random.seed(42)
    a = hook_formulas.pick_formula()
    random.seed(42)
    b = hook_formulas.pick_formula()
    assert a == b


def test_formula_weights_default_when_no_history():
    """No history file → formula_weights returns empty / default uniform."""
    weights = hook_perf.formula_weights()
    # Either {} (no data) or a dict mapping formula -> float
    assert isinstance(weights, dict)
    for k, v in weights.items():
        assert isinstance(v, (int, float))


def test_record_choice_does_not_raise(tmp_path, monkeypatch):
    """Recording a formula choice should never raise even without history."""
    # Redirect history file to a temp location
    monkeypatch.setattr(hook_perf, "PERF_PATH", tmp_path / "hook_perf.yaml")
    hook_perf.record_choice(video_id=999, formula_id="curiosity_gap")
    # File should now exist
    assert (tmp_path / "hook_perf.yaml").exists()


# -----------------------------------------------------------------------------
# Cold-start scoring tests
#
# The bug being pinned: pre-fix, ``refresh_weights`` scored every formula
# identically (0.4) on a young channel because retention was at the ceiling
# (1.0) and sub-rate was 0 for everyone. 87 videos of telemetry produced
# zero ranking differentiation. The cold-start fallback adds a views term
# so the bandit can rank formulas by *something* until subs start flowing.
# -----------------------------------------------------------------------------

def _run_refresh_with_stubbed_analytics(
        monkeypatch, tmp_path, video_formula_views_subs):
    """Helper: drive ``refresh_weights`` end-to-end with fake YT analytics.

    ``video_formula_views_subs`` is a list of
    ``(video_id, external_id, formula_id, views, subs, retention_pct)``
    tuples. Returns the computed weights dict.
    """
    perf_path = tmp_path / "hook_perf.yaml"
    monkeypatch.setattr(hook_perf, "PERF_PATH", perf_path)

    # Pre-populate the per-video formula choices file.
    for vid, _ext, fid, _v, _s, _r in video_formula_views_subs:
        hook_perf.record_choice(video_id=vid, formula_id=fid)

    # Stub the DB query path. ``refresh_weights`` queries Video.id +
    # external_id for the ext map, then re-queries with views in
    # cold-start mode.
    from core import hook_perf as hp_mod

    class _FakeVideo:
        def __init__(self, vid, ext, views):
            self.id = vid
            self.external_id = ext
            self.views = views

    fake_videos = [
        _FakeVideo(vid, ext, views)
        for vid, ext, _f, views, _s, _r in video_formula_views_subs
    ]

    class _FakeQuery:
        def __init__(self, rows):
            self._rows = rows
        def filter(self, *a, **kw):
            # Mimic ``Video.external_id.isnot(None)`` and ``Video.views.isnot(None)``
            return self
        def all(self):
            return list(self._rows)

    class _FakeSession:
        def __init__(self, rows):
            self._rows = rows
        def query(self, *a, **kw):
            return _FakeQuery(self._rows)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def commit(self): pass
        def rollback(self): pass
        def close(self): pass

    from contextlib import contextmanager

    @contextmanager
    def _fake_get_session():
        yield _FakeSession(fake_videos)

    monkeypatch.setattr(hp_mod.db, "get_session", _fake_get_session)

    # Stub YT analytics → return per-external-id stats.
    analytics = {
        ext: {
            "views": views,
            "avg_view_percentage": ret,
            "subscribers_gained": subs,
        }
        for _v, ext, _f, views, subs, ret in video_formula_views_subs
    }
    import core.youtube_analytics as ya
    monkeypatch.setattr(ya, "fetch_retention", lambda eids, days=90: analytics)

    return hook_perf.refresh_weights()


def test_cold_start_differentiates_formulas_by_views(monkeypatch, tmp_path):
    """When NO formula has subs > 0, the bandit must still rank formulas.
    Pre-fix all weights were 0.4; now a high-views formula must beat a
    low-views formula even though both saturate retention."""
    weights = _run_refresh_with_stubbed_analytics(
        monkeypatch, tmp_path,
        [
            # formula A: viral (50 views/video avg) but no subs
            (1, "ext_a1", "viral_A", 50, 0, 100.0),
            (2, "ext_a2", "viral_A", 80, 0, 100.0),
            # formula B: low views but no subs either
            (3, "ext_b1", "quiet_B", 3, 0, 100.0),
            (4, "ext_b2", "quiet_B", 5, 0, 100.0),
        ],
    )
    assert weights["viral_A"] > weights["quiet_B"], (
        "cold-start must rank by views when sub-rate is uniform zero"
    )
    # Pre-fix: both formulas would have been 0.4. Post-fix: viral_A
    # gets a meaningful views bonus.
    assert weights["viral_A"] != weights["quiet_B"]


def test_steady_state_uses_sub_rate(monkeypatch, tmp_path):
    """As soon as ANY formula starts producing subs, the scoring must
    transition back to the sub-rate-led model — otherwise the bandit
    keeps optimising for views even when actual conversions matter."""
    weights = _run_refresh_with_stubbed_analytics(
        monkeypatch, tmp_path,
        [
            # formula A: many views, no subs — should LOSE in steady-state mode
            (1, "ext_a1", "viral_A", 1000, 0, 70.0),
            (2, "ext_a2", "viral_A", 1000, 0, 70.0),
            # formula B: fewer views, but actually converting — should WIN
            (3, "ext_b1", "converter_B", 100, 5, 65.0),
            (4, "ext_b2", "converter_B", 100, 5, 65.0),
        ],
    )
    # converter_B has sub_rate = 5/100 = 0.05 → sub_norm = 1.0
    # viral_A has sub_rate = 0 → sub_norm = 0
    # In steady-state (any_subs=True), sub_norm dominates (0.6 weight).
    assert weights["converter_B"] > weights["viral_A"]


def test_cold_start_detail_includes_mode_marker(monkeypatch, tmp_path):
    """The ``detail`` block must record which scoring mode was used so
    the operator's retention_audit can show it explicitly. Otherwise
    a stuck cold-start (which is bad long-term — it means subs never
    arrived) looks identical to a healthy steady state."""
    _run_refresh_with_stubbed_analytics(
        monkeypatch, tmp_path,
        [
            (1, "ext_1", "F", 10, 0, 80.0),
            (2, "ext_2", "F", 20, 0, 90.0),
        ],
    )
    import yaml
    with open(tmp_path / "hook_perf.yaml", encoding="utf-8") as f:
        saved = yaml.safe_load(f)
    assert saved["detail"]["F"]["mode"] == "cold_start"
    assert "avg_views" in saved["detail"]["F"]
