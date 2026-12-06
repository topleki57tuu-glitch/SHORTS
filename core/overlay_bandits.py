"""
Per-overlay binary A/B bandits.

The four "heavy" visual overlays — quiz_card, audio_waveform,
neon_glow, split_screen — were globally toggled via static config
flags. That meant once we decided "neon_glow is good", every single
video got it; if it actually hurt 30% of niches we'd never know.

This module turns each overlay into its own **binary bandit**
(``on`` / ``off`` arms) that picks per video, records the decision,
and reweights itself from observed retention. Same lifecycle as the
existing text-side bandits (``cta_optimizer``, ``viral_templates``):

  ``should_fire(name)``           — call at compose time
  ``record_decision(vid, name, on)`` — pipeline persists the pick
  ``refresh_weights()``           — orchestrator pulls fresh
                                     retention and updates probs

Storage: one YAML per registered overlay under
``data/overlay_bandits/<name>.yaml``::

    videos:
      "117": true
      "118": false
    weights:
      on:  0.62
      off: 0.41
    detail:
      on:  {n_samples: 14, mean_retention: 62.3}
      off: {n_samples: 11, mean_retention: 41.2}

Cold-start: 50/50 probability. Once both arms have at least
``MIN_SAMPLES_PER_ARM`` measured videos AND their mean-retention
difference is statistically meaningful (>= ``MIN_DELTA``),  we tilt
the firing probability toward the better arm. We never go beyond
``EXPLORATION_FLOOR`` either side — keeps both arms learning.

Design notes
------------
* The "off" arm still costs us nothing at render time (we just skip
  the overlay) — pure observational arm.
* We only refresh weights from videos that have BOTH a recorded
  decision AND ``avg_view_pct`` populated. Single-video noise is
  filtered by the MIN_SAMPLES gate.
* The module is opt-in per overlay via
  ``OVERLAY_BANDIT_<NAME>_ENABLED`` settings flag. When the bandit
  is disabled, ``should_fire`` falls back to the legacy global
  flag (e.g. ``NEON_GLOW_ENABLED``) so behaviour is unchanged.
"""
from __future__ import annotations

import random
import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from core.logger import logger


# ─── Registry ──────────────────────────────────────────────────────────────
#
# Maps the bandit ``name`` (used in ``should_fire`` calls and YAML
# filenames) to the legacy global flag we fall back to when the
# bandit itself is disabled. Keep this in sync with the overlay
# call sites in ``core/video_composer.py``.

_REGISTRY: dict[str, str] = {
    "quiz_card":       "QUIZ_CARDS_ENABLED",
    "audio_waveform":  "AUDIO_WAVEFORM_ENABLED",
    "neon_glow":       "NEON_GLOW_ENABLED",
    "split_screen":    "SPLIT_SCREEN_SATISFYING_ENABLED",
}


# ─── Tunables ──────────────────────────────────────────────────────────────

MIN_SAMPLES_PER_ARM = 5     # need both arms' measured >=5 before reweighting
MIN_DELTA = 2.0             # mean-retention delta in percentage points
COLD_START_P_ON = 0.5       # 50/50 until we have data
EXPLORATION_FLOOR = 0.20    # never go below 20% / above 80%


# ─── Storage ───────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parent.parent
_BANDIT_DIR = _ROOT / "data" / "overlay_bandits"
_lock = threading.Lock()


def _path_for(name: str) -> Path:
    return _BANDIT_DIR / f"{name}.yaml"


def _load(name: str) -> dict:
    p = _path_for(name)
    if not p.exists():
        return {"videos": {}, "weights": {}, "detail": {}}
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:
        logger.warning(f"overlay_bandits[{name}]: load failed ({e})")
        return {"videos": {}, "weights": {}, "detail": {}}
    d.setdefault("videos", {})
    d.setdefault("weights", {})
    d.setdefault("detail", {})
    return d


def _save(name: str, d: dict) -> None:
    p = _path_for(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        p.write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    except Exception as e:
        logger.warning(f"overlay_bandits[{name}]: save failed ({e})")


# ─── Settings helpers ──────────────────────────────────────────────────────

def _bandit_enabled(name: str) -> bool:
    """Per-overlay master switch ``OVERLAY_BANDIT_<NAME>_ENABLED``.

    Defaults to ``False`` — opt-in so existing prod behaviour stays
    deterministic until the operator switches a flag.
    """
    try:
        from config import settings
        flag = f"OVERLAY_BANDIT_{name.upper()}_ENABLED"
        return bool(getattr(settings, flag, False))
    except Exception:
        return False


def _legacy_flag(name: str) -> bool:
    """Global on/off flag we fall back to when the bandit is off."""
    try:
        from config import settings
        return bool(getattr(settings, _REGISTRY.get(name, ""), False))
    except Exception:
        return False


# ─── Public API ────────────────────────────────────────────────────────────

def should_fire(name: str) -> bool:
    """Decide whether the named overlay should activate for THIS render.

    Three decision layers, checked in order:

    1. Unknown overlay name → False (defensive: don't render mystery FX).
    2. Bandit disabled in settings → fall back to the legacy global flag.
       This is the path most installs take: behaviour stays static.
    3. Bandit enabled → epsilon-greedy pick using current weights.
    """
    if name not in _REGISTRY:
        return False
    if name == "split_screen":
        return False
    if not _bandit_enabled(name):
        return _legacy_flag(name)

    with _lock:
        d = _load(name)
    weights = d.get("weights") or {}
    p_on = float(weights.get("on", COLD_START_P_ON))
    # Exploration floor is dynamic: meta_bandit recommends a wider
    # exploration window when this bandit is actively moving (learning),
    # narrower when it's settled. Falls back to the static floor when
    # the meta-bandit hasn't observed us yet.
    floor = EXPLORATION_FLOOR
    try:
        from core import meta_bandit
        # The meta-bandit observes ``overlays`` as a single label
        # (the orchestrator key) so all 4 overlay bandits share its
        # epsilon recommendation. That's intentional: they're tied
        # to the same retention signal.
        eps = meta_bandit.epsilon_for("overlays")
        # Treat eps as the half-width: floor = 0.5 - eps gives
        # symmetric exploration around 50/50.
        floor = max(meta_bandit.MIN_EPSILON, min(0.5 - 0.05, 0.5 - eps))
    except Exception:
        pass
    p_on = max(floor, min(1.0 - floor, p_on))
    fire = random.random() < p_on
    return fire


def record_decision(video_id: int, name: str, fired: bool) -> None:
    """Persist the per-video decision so :func:`refresh_weights` can
    later credit / debit retention to the right arm.

    Idempotent — overwrites any existing entry for the same video.
    No-op when ``name`` is not registered.
    """
    if name not in _REGISTRY:
        return
    with _lock:
        d = _load(name)
        d["videos"][str(int(video_id))] = bool(fired)
        _save(name, d)


def pick(video_id: int, name: str) -> bool:
    """Combo: roll the bandit AND record the decision in one call.

    Convenience for the video composer — avoids forgetting to call
    :func:`record_decision` afterward (the bug pattern we observed
    in the text-side bandits before this orchestrator existed).
    """
    decision = should_fire(name)
    try:
        record_decision(video_id, name, decision)
    except Exception as e:
        logger.debug(f"overlay_bandits[{name}]: record_decision failed ({e})")
    return decision


def weights_now(name: str) -> dict[str, float]:
    """Return the current arm probabilities for inspection.

    Defensive: returns a fresh dict so callers can't mutate the cache.
    """
    if name not in _REGISTRY:
        return {}
    d = _load(name)
    w = d.get("weights") or {}
    return {"on":  float(w.get("on",  COLD_START_P_ON)),
             "off": float(w.get("off", 1.0 - COLD_START_P_ON))}


# ─── Refresh ───────────────────────────────────────────────────────────────

def _retention_lookup(video_ids: list[int]) -> dict[int, float]:
    """Pull ``avg_view_pct`` for the given video IDs. None values dropped."""
    if not video_ids:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = (s.query(Video.id, Video.avg_view_pct)
                     .filter(Video.id.in_(video_ids)).all())
        out: dict[int, float] = {}
        for vid, pct in rows:
            if pct is None:
                continue
            try:
                out[int(vid)] = float(pct)
            except (TypeError, ValueError):
                continue
        return out
    except Exception as e:
        logger.warning(f"overlay_bandits: db lookup failed ({e})")
        return {}


def _refresh_one(name: str) -> dict:
    """Recompute one bandit's weights from observed retention."""
    d = _load(name)
    by_video: dict = dict(d.get("videos") or {})
    if not by_video:
        return d.get("weights") or {}
    ids = []
    for vid_str in by_video:
        try:
            ids.append(int(vid_str))
        except (TypeError, ValueError):
            continue
    retention = _retention_lookup(ids)

    on_vals: list[float] = []
    off_vals: list[float] = []
    for vid_str, fired in by_video.items():
        try:
            r = retention.get(int(vid_str))
        except (TypeError, ValueError):
            continue
        if r is None:
            continue
        (on_vals if fired else off_vals).append(r)

    detail = {
        "on":  {"n_samples": len(on_vals),
                 "mean_retention": (sum(on_vals) / len(on_vals)) if on_vals else 0.0},
        "off": {"n_samples": len(off_vals),
                 "mean_retention": (sum(off_vals) / len(off_vals)) if off_vals else 0.0},
        "last_refreshed_at": datetime.now(timezone.utc).isoformat(),
    }

    if (len(on_vals) < MIN_SAMPLES_PER_ARM
            or len(off_vals) < MIN_SAMPLES_PER_ARM):
        # Cold start — keep 50/50, just persist detail for inspection.
        weights = {"on":  COLD_START_P_ON,
                   "off": 1.0 - COLD_START_P_ON}
        d["weights"] = weights
        d["detail"] = detail
        _save(name, d)
        return weights

    on_mean = detail["on"]["mean_retention"]
    off_mean = detail["off"]["mean_retention"]
    delta = on_mean - off_mean
    if abs(delta) < MIN_DELTA:
        # Statistically a wash — keep 50/50 to preserve exploration.
        weights = {"on": 0.5, "off": 0.5}
    else:
        # Smooth tilt: convert delta into a sigmoid-ish weight in
        # [EXPLORATION_FLOOR, 1 - EXPLORATION_FLOOR]. A 10pp retention
        # delta lands at the edge of the band.
        scale = max(0.0, min(1.0, abs(delta) / 10.0))
        if delta > 0:
            p_on = 0.5 + (0.5 - EXPLORATION_FLOOR) * scale
        else:
            p_on = 0.5 - (0.5 - EXPLORATION_FLOOR) * scale
        weights = {"on": round(p_on, 3), "off": round(1.0 - p_on, 3)}

    d["weights"] = weights
    d["detail"] = detail
    _save(name, d)
    logger.info(
        f"overlay_bandits[{name}]: refreshed "
        f"(on n={detail['on']['n_samples']} mean={on_mean:.1f}%, "
        f"off n={detail['off']['n_samples']} mean={off_mean:.1f}%) "
        f"-> p_on={weights['on']:.2f}"
    )
    return weights


def refresh_weights() -> dict[str, dict]:
    """Refresh every registered overlay bandit. Returns
    ``{overlay: {arm: weight}}``.

    Designed to be plugged into ``core.bandit_feedback._BANDITS`` so
    each analytics-refresh cycle reweights the visual side too.
    """
    out: dict[str, dict] = {}
    for name in _REGISTRY:
        try:
            out[name] = _refresh_one(name)
        except Exception as e:
            logger.warning(f"overlay_bandits[{name}]: refresh failed ({e})")
            out[name] = {}
    return out


__all__ = [
    "should_fire", "record_decision", "weights_now",
    "refresh_weights", "_REGISTRY",
]
