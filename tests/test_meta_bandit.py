"""
Regression tests for ``core.meta_bandit``.

Pin the allocator contract:

* First-time observation → DEFAULT_EPSILON.
* Identical weights twice → movement=0 → epsilon decays toward MIN.
* Big weight movement → epsilon grows toward MAX (smoothed).
* Output always clamped to [MIN_EPSILON, MAX_EPSILON].
* Heterogeneous weight shapes (flat / nested / list) all flatten cleanly.
* Wired into bandit_feedback.refresh_all so epsilons update each cycle.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_storage(tmp_path, monkeypatch):
    from core import meta_bandit as mb
    monkeypatch.setattr(mb, "_PATH", tmp_path / "meta_bandit.yaml")
    yield


# ─── Cold start ────────────────────────────────────────────────────────────

def test_cold_start_returns_default_epsilon():
    from core import meta_bandit as mb
    assert mb.epsilon_for("never_seen") == mb.DEFAULT_EPSILON


# ─── observe / movement / smoothing ─────────────────────────────────────────

def test_zero_movement_decays_toward_min():
    """A bandit whose weights don't change → settled → epsilon ↓."""
    from core import meta_bandit as mb
    weights = {"on": 0.6, "off": 0.4}
    e0 = mb.observe("hook_perf", weights)
    e1 = mb.observe("hook_perf", weights)
    e2 = mb.observe("hook_perf", weights)
    assert e0 >= e1 >= e2
    assert e2 >= mb.MIN_EPSILON
    # Several iterations of zero movement should approach MIN.
    for _ in range(20):
        e_last = mb.observe("hook_perf", weights)
    assert abs(e_last - mb.MIN_EPSILON) < 0.01


def test_large_movement_pushes_epsilon_up():
    """A bandit with rapidly changing weights gets a larger budget."""
    from core import meta_bandit as mb
    e_initial = mb.observe("cta", {"a": 1.0, "b": 0.0, "c": 0.0})
    # Big swap — L1 distance = 2.0
    e_after = mb.observe("cta", {"a": 0.0, "b": 0.0, "c": 1.0})
    assert e_after > e_initial


def test_epsilon_clamped_to_max():
    from core import meta_bandit as mb
    # Even with extreme movement, never above MAX.
    mb.observe("cta", {"a": 1.0})
    for _ in range(20):
        eps = mb.observe("cta", {"a": 1.0 if _ % 2 else 0.0})
    assert eps <= mb.MAX_EPSILON + 1e-6


def test_per_label_isolation():
    from core import meta_bandit as mb
    mb.observe("cta", {"a": 1.0, "b": 0.0})
    mb.observe("cta", {"a": 0.0, "b": 1.0})  # big movement → high eps
    for _ in range(5):
        mb.observe("hook", {"x": 0.5, "y": 0.5})  # zero movement → low eps

    e_cta = mb.epsilon_for("cta")
    e_hook = mb.epsilon_for("hook")
    assert e_cta > e_hook


# ─── _flatten_weights edge cases ────────────────────────────────────────────

def test_flatten_handles_nested_dict():
    from core.meta_bandit import _flatten_weights
    nested = {"neon_glow": {"on": 0.6, "off": 0.4},
              "quiz_card": {"on": 0.7, "off": 0.3}}
    flat = _flatten_weights(nested)
    assert flat["neon_glow.on"] == 0.6
    assert flat["quiz_card.off"] == 0.3
    assert len(flat) == 4


def test_flatten_handles_list_of_pairs():
    from core.meta_bandit import _flatten_weights
    flat = _flatten_weights([("a", 0.7), ("b", 0.3)])
    assert flat == {"a": 0.7, "b": 0.3}


def test_flatten_handles_garbage_returns_empty():
    from core.meta_bandit import _flatten_weights
    assert _flatten_weights(None) == {}
    assert _flatten_weights("not a dict") == {}
    assert _flatten_weights({"k": "not a number"}) == {}


# ─── L1 distance ────────────────────────────────────────────────────────────

def test_l1_distance_basic():
    from core.meta_bandit import _l1_distance
    a = {"x": 0.6, "y": 0.4}
    b = {"x": 0.4, "y": 0.6}
    assert _l1_distance(a, b) == pytest.approx(0.4, abs=1e-6)


def test_l1_distance_handles_missing_keys():
    from core.meta_bandit import _l1_distance
    assert _l1_distance({"x": 0.6}, {"y": 0.4}) == pytest.approx(1.0, abs=1e-6)


# ─── snapshot / API surface ─────────────────────────────────────────────────

def test_snapshot_includes_all_labels():
    from core import meta_bandit as mb
    mb.observe("cta", {"a": 0.5})
    mb.observe("hook", {"x": 0.7})
    snap = mb.snapshot()
    assert set(snap["epsilons"].keys()) == {"cta", "hook"}
    assert "last_movement" in snap


# ─── Wiring into bandit_feedback ───────────────────────────────────────────

def test_bandit_feedback_calls_meta_bandit_observe(monkeypatch, tmp_path):
    """Sanity: bandit_feedback.refresh_all must feed observed weights
    to meta_bandit.observe so epsilons update each cycle."""
    from core import bandit_feedback as bf
    from core import meta_bandit as mb
    monkeypatch.setattr(mb, "_PATH", tmp_path / "meta_bandit.yaml")

    # Stub the registry to a single fake bandit returning known weights.
    monkeypatch.setattr(bf, "_BANDITS", (("test.module", "fake_bandit"),))

    def _fake_refresh_one(_mod_path):
        return {"a": 0.7, "b": 0.3}
    monkeypatch.setattr(bf, "_refresh_one", _fake_refresh_one)

    bf.refresh_all()

    # meta_bandit must have an entry for "fake_bandit".
    snap = mb.snapshot()
    assert "fake_bandit" in snap["epsilons"]


# ─── Integration with overlay_bandits ──────────────────────────────────────

def test_overlay_bandits_consults_meta_epsilon(monkeypatch, tmp_path):
    """``overlay_bandits.should_fire`` must read meta_bandit.epsilon_for
    when the bandit is enabled — not just the static floor."""
    from core import overlay_bandits as ob
    from core import meta_bandit as mb
    from unittest.mock import MagicMock

    monkeypatch.setattr(ob, "_BANDIT_DIR", tmp_path / "ob")
    monkeypatch.setattr(mb, "_PATH", tmp_path / "meta_bandit.yaml")

    fake_settings = MagicMock(spec=[])
    fake_settings.OVERLAY_BANDIT_NEON_GLOW_ENABLED = True
    monkeypatch.setattr("config.settings", fake_settings)

    # Force a tight meta-bandit epsilon (settled state).
    for _ in range(20):
        mb.observe("overlays", {"on": 0.5, "off": 0.5})
    settled_eps = mb.epsilon_for("overlays")
    assert abs(settled_eps - mb.MIN_EPSILON) < 0.01

    # Set an extreme weight; with tight meta epsilon, should_fire
    # respects the narrow band around 0.5.
    ob._save("neon_glow", {"videos": {}, "weights": {"on": 0.9, "off": 0.1},
                            "detail": {}})

    fires = sum(ob.should_fire("neon_glow") for _ in range(2000))
    # With tight epsilon (=MIN_EPSILON=0.05), floor = 0.5 - 0.05 = 0.45.
    # So p_on is clamped to max 0.55, not 0.9.
    p_on = fires / 2000
    assert p_on < 0.65, f"meta-bandit not consulted (p_on={p_on:.2f})"
