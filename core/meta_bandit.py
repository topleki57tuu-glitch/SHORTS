"""
Meta-bandit allocator — exploration budget across the 12 leaf bandits.

The leaf bandits (cta_optimizer, viral_templates, hook_perf, …,
overlay_bandits) all run with the same fixed exploration epsilon.
That's wasteful: at any given moment one or two of them are doing
ALL the work of moving retention, the rest are settled. We should
spend more exploration on bandits that recently produced large
retention swings, and less on bandits whose arms are clearly
converged.

This module measures, after each ``bandit_feedback.refresh_all``
cycle, how much each leaf bandit's weights *moved* since the last
cycle. Bandits with bigger weight-movement are the ones currently
doing real learning — they get a higher epsilon. Settled bandits
get a lower one. The allocation is bounded so no bandit ever falls
below ``MIN_EPSILON`` (keep some learning) or above ``MAX_EPSILON``
(don't degenerate to pure random).

Storage: ``data/meta_bandit.yaml``::

    last_weights:
      cta_optimizer:    {arm_a: 0.6, arm_b: 0.4}
      hook_perf:        {short: 0.7, long: 0.3}
      ...
    last_movement:                # L1 distance vs prior snapshot
      cta_optimizer: 0.04
      hook_perf:     0.18
    epsilons:
      cta_optimizer: 0.10
      hook_perf:     0.30         # got more budget — actively learning
    last_updated_at: ...

Public API:

  ``observe(bandit_label, weights)``  — called once per refresh cycle
    by ``bandit_feedback._BANDITS`` for each leaf
  ``epsilon_for(bandit_label) -> float`` — what each leaf should use
    when it picks (leaves can read this if they want; default flow
    is they ignore it and stick to their fixed epsilon — no behaviour
    change unless the leaf is updated to consult us)
  ``snapshot()`` — stats for dashboard

This module is **observation-only by default** — it computes
recommended epsilons but doesn't force them. Leaf bandits can opt-in
by reading ``epsilon_for(label)`` instead of their hardcoded
constant. We expose the data without dictating the policy.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from core.logger import logger


# ─── Tunables ──────────────────────────────────────────────────────────────

MIN_EPSILON = 0.05
MAX_EPSILON = 0.40
DEFAULT_EPSILON = 0.15
# When recent movement < this, the bandit is considered "settled" and
# epsilon decays toward MIN_EPSILON. Above this, it's "active" and
# decays toward MAX_EPSILON.
MOVEMENT_THRESHOLD = 0.05
# Smoothing factor: new_epsilon = (1-α)*old + α*target. Small α keeps
# the allocator stable across noisy refreshes.
SMOOTHING_ALPHA = 0.3


# ─── Storage ───────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parent.parent
_PATH = _ROOT / "data" / "meta_bandit.yaml"
_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict:
    if not _PATH.exists():
        return {"last_weights": {}, "last_movement": {},
                "epsilons": {}, "last_updated_at": None}
    try:
        d = yaml.safe_load(_PATH.read_text(encoding="utf-8")) or {}
    except Exception as e:
        logger.warning(f"meta_bandit: load failed ({e})")
        return {"last_weights": {}, "last_movement": {},
                "epsilons": {}, "last_updated_at": None}
    d.setdefault("last_weights", {})
    d.setdefault("last_movement", {})
    d.setdefault("epsilons", {})
    return d


def _save(d: dict) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        _PATH.write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False),
                         encoding="utf-8")
    except Exception as e:
        logger.warning(f"meta_bandit: save failed ({e})")


# ─── Math ──────────────────────────────────────────────────────────────────

def _l1_distance(a: dict, b: dict) -> float:
    """L1 distance between two arm-weight dicts.

    Treats missing keys as 0. Always non-negative; equal dicts give 0.
    """
    keys = set(a.keys()) | set(b.keys())
    if not keys:
        return 0.0
    return sum(abs(float(a.get(k, 0.0)) - float(b.get(k, 0.0))) for k in keys)


def _recommended_epsilon(movement: float, current: float) -> float:
    """Smooth-update toward MIN/MAX based on movement magnitude.

    Settled bandit (movement < THRESHOLD): target = MIN_EPSILON.
    Active bandit (movement >= THRESHOLD): target scales toward
    MAX_EPSILON proportionally to how big the move was.
    """
    if movement < MOVEMENT_THRESHOLD:
        target = MIN_EPSILON
    else:
        # Linear interpolation: movement of 2*THRESHOLD → MAX_EPSILON.
        scale = min(1.0, (movement - MOVEMENT_THRESHOLD) /
                    (MOVEMENT_THRESHOLD * 2))
        target = MIN_EPSILON + (MAX_EPSILON - MIN_EPSILON) * scale

    new = (1 - SMOOTHING_ALPHA) * current + SMOOTHING_ALPHA * target
    return max(MIN_EPSILON, min(MAX_EPSILON, new))


# ─── Public API ────────────────────────────────────────────────────────────

def _flatten_weights(weights) -> dict:
    """Best-effort coercion of a leaf bandit's weights into ``{key: float}``.

    Different leaves return different shapes:
      - Simple: ``{"on": 0.6, "off": 0.4}``
      - Nested per-overlay: ``{"neon_glow": {"on": ...}, ...}``
      - List of (key, weight): legacy format

    We flatten everything to a single dict of leaf→float so L1 works.
    """
    if weights is None:
        return {}
    if isinstance(weights, dict):
        flat: dict[str, float] = {}
        for k, v in weights.items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    try:
                        flat[f"{k}.{k2}"] = float(v2)
                    except (TypeError, ValueError):
                        continue
            else:
                try:
                    flat[str(k)] = float(v)
                except (TypeError, ValueError):
                    continue
        return flat
    if isinstance(weights, (list, tuple)):
        flat = {}
        for item in weights:
            try:
                k, v = item
                flat[str(k)] = float(v)
            except Exception:
                continue
        return flat
    return {}


def observe(bandit_label: str, weights) -> float:
    """Record this bandit's latest weights and update its recommended
    epsilon. Returns the new epsilon (also persisted in
    ``data/meta_bandit.yaml``).

    Idempotent at the storage level — calling twice in a row with
    the same weights produces zero movement → epsilon decays to MIN.
    """
    if not bandit_label:
        return DEFAULT_EPSILON
    flat = _flatten_weights(weights)

    with _lock:
        d = _load()
        prior = d["last_weights"].get(bandit_label) or {}
        movement = _l1_distance(prior, flat)
        current_eps = float(d["epsilons"].get(bandit_label, DEFAULT_EPSILON))
        new_eps = _recommended_epsilon(movement, current_eps)

        d["last_weights"][bandit_label] = flat
        d["last_movement"][bandit_label] = round(movement, 4)
        d["epsilons"][bandit_label] = round(new_eps, 4)
        d["last_updated_at"] = _now_iso()
        _save(d)
    logger.info(
        f"meta_bandit: {bandit_label} movement={movement:.3f} "
        f"epsilon -> {new_eps:.3f}"
    )
    return new_eps


def epsilon_for(bandit_label: str) -> float:
    """Return the meta-bandit's recommended epsilon for ``label``.

    Cold-start (label never observed): returns ``DEFAULT_EPSILON``.
    Leaf bandits can opt-in by consulting this; if they don't, behaviour
    is unchanged — the meta-bandit then just produces telemetry.
    """
    if not bandit_label:
        return DEFAULT_EPSILON
    d = _load()
    return float(d.get("epsilons", {}).get(bandit_label, DEFAULT_EPSILON))


def snapshot() -> dict:
    """Stats blob for the dashboard /api/self-healing endpoint."""
    d = _load()
    return {
        "epsilons": d.get("epsilons") or {},
        "last_movement": d.get("last_movement") or {},
        "last_updated_at": d.get("last_updated_at"),
    }


__all__ = ["observe", "epsilon_for", "snapshot",
           "MIN_EPSILON", "MAX_EPSILON", "DEFAULT_EPSILON",
           "MOVEMENT_THRESHOLD", "SMOOTHING_ALPHA"]
