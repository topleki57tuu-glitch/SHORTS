"""
Regression tests for ``core.bandit_feedback``.

Pin the orchestrator contract:

* ``refresh_all()`` calls ``refresh_weights()`` on every registered
  bandit module and aggregates the result.
* A single bandit raising must not abort the rest.
* A bandit module without ``refresh_weights`` is skipped, not crashed.
"""
from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pytest


def _install_fake_module(name: str, refresh_fn) -> None:
    """Drop a synthetic module into ``sys.modules`` for the duration
    of the test. ``refresh_fn`` may be ``None`` to mimic a module
    that doesn't expose ``refresh_weights``."""
    mod = types.ModuleType(name)
    if refresh_fn is not None:
        mod.refresh_weights = refresh_fn  # type: ignore[attr-defined]
    sys.modules[name] = mod


@pytest.fixture
def fake_bandits(monkeypatch):
    """Replace the real bandit registry with a controlled stub set."""
    from core import bandit_feedback as bf

    calls: dict[str, int] = {}

    def make(label: str, *, weights: dict[str, float] | None = None,
             raises: Exception | None = None,
             missing: bool = False):
        if missing:
            return None
        def _refresh():
            calls[label] = calls.get(label, 0) + 1
            if raises:
                raise raises
            return weights if weights is not None else {label: 1.0}
        return _refresh

    fake_registry = (
        ("fake.bandit.alpha", "alpha"),
        ("fake.bandit.beta",  "beta"),
        ("fake.bandit.gamma", "gamma"),
        ("fake.bandit.delta", "delta"),
    )
    monkeypatch.setattr(bf, "_BANDITS", fake_registry)

    yield {"calls": calls, "make": make, "registry": fake_registry}

    # Clean up the synthetic modules so they don't leak into
    # subsequent tests.
    for path, _ in fake_registry:
        sys.modules.pop(path, None)


# ─── Happy path ──────────────────────────────────────────────────────────────

def test_refresh_all_calls_every_registered_bandit(fake_bandits):
    from core import bandit_feedback as bf

    _install_fake_module("fake.bandit.alpha",
                         fake_bandits["make"]("alpha", weights={"a": 0.4}))
    _install_fake_module("fake.bandit.beta",
                         fake_bandits["make"]("beta",  weights={"b": 0.6}))
    _install_fake_module("fake.bandit.gamma",
                         fake_bandits["make"]("gamma", weights={"c": 0.9}))
    _install_fake_module("fake.bandit.delta",
                         fake_bandits["make"]("delta", weights={"d": 0.1}))

    summary = bf.refresh_all()

    assert fake_bandits["calls"] == {"alpha": 1, "beta": 1,
                                     "gamma": 1, "delta": 1}
    assert summary["alpha"] == {"a": 0.4}
    assert summary["beta"]  == {"b": 0.6}
    assert summary["gamma"] == {"c": 0.9}
    assert summary["delta"] == {"d": 0.1}


# ─── Resilience ──────────────────────────────────────────────────────────────

def test_one_failing_bandit_does_not_block_others(fake_bandits):
    """A bandit raising must mark itself skipped and let the rest run."""
    from core import bandit_feedback as bf

    _install_fake_module("fake.bandit.alpha",
                         fake_bandits["make"]("alpha",
                                              raises=RuntimeError("nope")))
    _install_fake_module("fake.bandit.beta",
                         fake_bandits["make"]("beta",  weights={"b": 1.0}))
    _install_fake_module("fake.bandit.gamma",
                         fake_bandits["make"]("gamma", weights={"c": 0.5}))
    _install_fake_module("fake.bandit.delta",
                         fake_bandits["make"]("delta", weights={"d": 0.7}))

    summary = bf.refresh_all()

    assert summary["alpha"] == {"_skipped": True}
    assert summary["beta"]  == {"b": 1.0}
    assert summary["gamma"] == {"c": 0.5}
    assert summary["delta"] == {"d": 0.7}


def test_module_without_refresh_weights_is_skipped(fake_bandits):
    """A bandit module that doesn't expose ``refresh_weights`` is skipped
    silently, not treated as an error."""
    from core import bandit_feedback as bf

    _install_fake_module("fake.bandit.alpha", None)  # has no fn
    _install_fake_module("fake.bandit.beta",
                         fake_bandits["make"]("beta",  weights={"b": 1.0}))
    _install_fake_module("fake.bandit.gamma",
                         fake_bandits["make"]("gamma", weights={"c": 0.5}))
    _install_fake_module("fake.bandit.delta",
                         fake_bandits["make"]("delta", weights={"d": 0.7}))

    summary = bf.refresh_all()

    assert summary["alpha"] == {"_skipped": True}
    assert summary["beta"]  == {"b": 1.0}


def test_unimportable_module_is_skipped(fake_bandits):
    """If we can't even import a module, return _skipped instead of crashing."""
    from core import bandit_feedback as bf
    # Don't install fake.bandit.alpha -> ImportError.
    _install_fake_module("fake.bandit.beta",
                         fake_bandits["make"]("beta",  weights={"b": 1.0}))
    _install_fake_module("fake.bandit.gamma",
                         fake_bandits["make"]("gamma", weights={"c": 0.5}))
    _install_fake_module("fake.bandit.delta",
                         fake_bandits["make"]("delta", weights={"d": 0.7}))

    summary = bf.refresh_all()
    assert summary["alpha"] == {"_skipped": True}
    assert summary["beta"]  == {"b": 1.0}


# ─── Registry sanity ─────────────────────────────────────────────────────────

def test_real_registry_imports_cleanly():
    """Smoke check on the real ``_BANDITS`` list — every module path
    in the registry must at least be importable in the current
    environment, otherwise prod runs are silently skipping bandits."""
    from core import bandit_feedback as bf
    import importlib

    for mod_path, label in bf._BANDITS:
        mod = importlib.import_module(mod_path)  # raises if broken
        # ``refresh_weights`` is the contract — surface mismatches
        # at test time rather than letting the orchestrator silently
        # skip them in prod.
        assert callable(getattr(mod, "refresh_weights", None)), (
            f"{mod_path} ({label}) has no callable refresh_weights()"
        )
