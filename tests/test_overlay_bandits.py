"""
Regression tests for ``core.overlay_bandits``.

Pin the binary-bandit contract for the four heavy visual overlays:

* ``should_fire`` falls back to the legacy global flag when the
  per-overlay bandit is disabled — the ship-it-without-changing-
  behaviour case.
* When enabled, ``should_fire`` rolls a probability respecting
  the ``EXPLORATION_FLOOR`` so neither arm dies.
* ``record_decision`` persists ``video_id -> bool`` to the YAML log.
* ``refresh_weights`` reads retention from the DB, computes per-arm
  means, and tilts the firing probability when the delta exceeds
  ``MIN_DELTA`` *and* both arms have ``MIN_SAMPLES_PER_ARM`` videos.
* Insufficient samples → 50/50 (cold-start preserved).
* ``pick`` is the atomic combo of ``should_fire`` + ``record_decision``.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def isolate_storage(tmp_path, monkeypatch):
    """Redirect the YAML directory so tests don't touch real bandits."""
    from core import overlay_bandits as ob
    monkeypatch.setattr(ob, "_BANDIT_DIR", tmp_path / "overlay_bandits")
    yield


def _stub_db(retention_by_id: dict[int, float]):
    rows = list(retention_by_id.items())

    class _Session:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def query(self, *a, **kw): return self
        def filter(self, *a, **kw): return self
        def all(self): return rows

    db_stub = MagicMock()
    db_stub.get_session.return_value = _Session()
    return db_stub


# ─── should_fire fallback to legacy flag ────────────────────────────────────

def test_should_fire_uses_legacy_flag_when_bandit_disabled(monkeypatch):
    """The default deployment path: bandit off → behave exactly like the
    static flag (NEON_GLOW_ENABLED etc) so prod stays deterministic."""
    from core import overlay_bandits as ob

    fake_settings = MagicMock(spec=[])
    fake_settings.OVERLAY_BANDIT_NEON_GLOW_ENABLED = False
    fake_settings.NEON_GLOW_ENABLED = True
    monkeypatch.setattr("config.settings", fake_settings)
    assert ob.should_fire("neon_glow") is True

    fake_settings.NEON_GLOW_ENABLED = False
    assert ob.should_fire("neon_glow") is False


def test_should_fire_returns_false_for_unknown_overlay():
    """Defensive: unknown name MUST NOT fire — defends against typos
    that would otherwise silently render mystery FX."""
    from core import overlay_bandits as ob
    assert ob.should_fire("totally_not_an_overlay") is False


# ─── should_fire bandit-driven path ─────────────────────────────────────────

def test_should_fire_respects_exploration_floor(monkeypatch):
    """Even with weights = {on: 1.0, off: 0.0} we never exceed
    ``1 - EXPLORATION_FLOOR`` — keeps both arms collecting data."""
    from core import overlay_bandits as ob

    fake_settings = MagicMock(spec=[])
    fake_settings.OVERLAY_BANDIT_NEON_GLOW_ENABLED = True
    monkeypatch.setattr("config.settings", fake_settings)

    # Force weights to fully one-sided.
    ob._save("neon_glow", {"videos": {}, "weights": {"on": 1.0, "off": 0.0},
                           "detail": {}})

    # Roll many times — never 100% on, never 0%, due to floor.
    fires = [ob.should_fire("neon_glow") for _ in range(2000)]
    n_on = sum(1 for f in fires if f)
    n_off = len(fires) - n_on
    # Both arms must have meaningful counts thanks to exploration floor.
    assert n_on > 100, "off arm overshadowed by exploration floor"
    assert n_off > 100, "exploration floor failed: 'off' should still sample"


# ─── record_decision ────────────────────────────────────────────────────────

def test_record_decision_persists_per_video():
    from core import overlay_bandits as ob
    ob.record_decision(101, "quiz_card", True)
    ob.record_decision(102, "quiz_card", False)
    d = ob._load("quiz_card")
    assert d["videos"]["101"] is True
    assert d["videos"]["102"] is False


def test_record_decision_unknown_overlay_is_noop():
    from core import overlay_bandits as ob
    ob.record_decision(1, "nope", True)
    # No crash — and no file created.
    assert not (ob._BANDIT_DIR / "nope.yaml").exists()


# ─── pick (atomic combo) ────────────────────────────────────────────────────

def test_pick_records_decision_atomically(monkeypatch):
    from core import overlay_bandits as ob

    fake_settings = MagicMock(spec=[])
    fake_settings.OVERLAY_BANDIT_NEON_GLOW_ENABLED = True
    monkeypatch.setattr("config.settings", fake_settings)

    fired = ob.pick(501, "neon_glow")
    d = ob._load("neon_glow")
    assert d["videos"]["501"] == fired


# ─── refresh_weights ────────────────────────────────────────────────────────

def test_refresh_keeps_cold_start_until_min_samples(monkeypatch):
    """Even with a clear retention delta, fewer than MIN_SAMPLES_PER_ARM
    videos in either arm must NOT shift the weights — defends against
    early-life noise."""
    from core import overlay_bandits as ob

    # 4 "on" videos (>>= retention), 4 "off" — both below threshold.
    for vid in (1, 2, 3, 4):
        ob.record_decision(vid, "neon_glow", True)
    for vid in (5, 6, 7, 8):
        ob.record_decision(vid, "neon_glow", False)

    measured = {1: 80, 2: 80, 3: 80, 4: 80,
                5: 40, 6: 40, 7: 40, 8: 40}
    monkeypatch.setattr("core.db.db", _stub_db(measured))

    ob._refresh_one("neon_glow")
    w = ob.weights_now("neon_glow")
    assert w["on"] == 0.5
    assert w["off"] == 0.5


def test_refresh_tilts_weights_when_delta_meaningful(monkeypatch):
    from core import overlay_bandits as ob

    # 6 of each arm — over MIN_SAMPLES_PER_ARM=5.
    for vid in range(10, 16):
        ob.record_decision(vid, "neon_glow", True)
    for vid in range(20, 26):
        ob.record_decision(vid, "neon_glow", False)

    # 'on' arm averages 75%, 'off' arm 50% → 25pp delta, far above MIN_DELTA.
    measured = {**{i: 75.0 for i in range(10, 16)},
                **{i: 50.0 for i in range(20, 26)}}
    monkeypatch.setattr("core.db.db", _stub_db(measured))

    ob._refresh_one("neon_glow")
    w = ob.weights_now("neon_glow")
    assert w["on"] > w["off"]
    # Capped by exploration floor — never above 0.8.
    assert w["on"] <= 1.0 - ob.EXPLORATION_FLOOR + 1e-6


def test_refresh_keeps_50_50_when_delta_below_threshold(monkeypatch):
    """Sub-2pp delta is statistical noise — preserve exploration."""
    from core import overlay_bandits as ob

    for vid in range(100, 106):
        ob.record_decision(vid, "audio_waveform", True)
    for vid in range(200, 206):
        ob.record_decision(vid, "audio_waveform", False)

    measured = {**{i: 60.5 for i in range(100, 106)},
                **{i: 60.0 for i in range(200, 206)}}  # 0.5pp delta
    monkeypatch.setattr("core.db.db", _stub_db(measured))

    ob._refresh_one("audio_waveform")
    w = ob.weights_now("audio_waveform")
    assert w["on"] == 0.5


def test_refresh_handles_db_failure(monkeypatch):
    """Broken DB connection must NOT raise — return current weights."""
    from core import overlay_bandits as ob
    ob.record_decision(1, "quiz_card", True)

    bad_db = MagicMock()
    bad_db.get_session.side_effect = RuntimeError("db down")
    monkeypatch.setattr("core.db.db", bad_db)

    # Must not raise; falls back to cold-start weights.
    ob._refresh_one("quiz_card")
    w = ob.weights_now("quiz_card")
    assert w == {"on": 0.5, "off": 0.5}


def test_refresh_weights_runs_all_registered(monkeypatch):
    """The orchestrator-callable ``refresh_weights`` must touch every
    overlay in ``_REGISTRY``, not just one."""
    from core import overlay_bandits as ob

    monkeypatch.setattr("core.db.db", _stub_db({}))
    out = ob.refresh_weights()
    assert set(out.keys()) == set(ob._REGISTRY.keys())


# ─── Orchestrator wiring ────────────────────────────────────────────────────

def test_overlay_bandits_appears_in_bandit_feedback_registry():
    """Pin the integration: bandit_feedback.refresh_all must touch us."""
    from core import bandit_feedback as bf
    labels = {label for _, label in bf._BANDITS}
    assert "overlays" in labels
