"""
Bandit feedback orchestrator.

Each retention-aware bandit module already exposes a
``refresh_weights()`` that pulls fresh analytics out of the DB and
recomputes its own weight table. The pieces were never wired
together though, so weights only updated when something else (a
dashboard click, a unit test) called them. That meant new
production bandits started cold and stayed cold for weeks.

This module owns the contract:

  ``refresh_all()`` — called immediately after
  ``analytics_persist.refresh_video_analytics()`` writes new
  retention numbers to the DB. Iterates the registered bandit
  modules, calls each one's ``refresh_weights()``, and returns a
  consolidated ``{module: weights_dict}`` snapshot for the operator
  log.

Failures inside one bandit *never* block the others — each call is
its own try / except. The summary log line shows which ones
updated and which were skipped, so a silent failure is easy to
spot in the prod log.
"""
from __future__ import annotations

import importlib
from typing import Any

from core.logger import logger


# Each entry is ``(module_path, label)``. Add a new bandit by
# appending here — no code in this file changes. Order matters
# only for the log line.
_BANDITS: tuple[tuple[str, str], ...] = (
    ("core.cta_optimizer",   "cta"),
    ("core.viral_templates", "viral_template"),
    ("core.hook_perf",       "hook_formula"),
    ("core.transitions",     "transition"),
    ("core.ken_burns",       "ken_burns"),
    ("core.title_perf",      "title"),
    ("core.music_perf",      "music"),
    ("core.broll_perf",      "broll"),
    ("core.visual_hook",     "visual_hook"),
    ("core.comment_bait",    "comment_bait"),
    ("core.ab_hook_length",  "hook_length"),
    ("core.overlay_bandits", "overlays"),
)


def _refresh_one(mod_path: str) -> dict[str, Any] | None:
    """Import ``mod_path`` and call its ``refresh_weights()`` if present.

    Returns the weight dict on success, ``None`` on any failure
    (missing module, missing function, runtime error). Errors are
    logged at WARNING level so they are visible in prod without
    being so loud that a flaky API ruins every analytics cycle.
    """
    try:
        mod = importlib.import_module(mod_path)
    except Exception as e:
        logger.warning(f"bandit_feedback: import {mod_path} failed ({e})")
        return None
    fn = getattr(mod, "refresh_weights", None)
    if not callable(fn):
        logger.debug(f"bandit_feedback: {mod_path} has no refresh_weights()")
        return None
    try:
        result = fn()
    except Exception as e:
        logger.warning(f"bandit_feedback: {mod_path}.refresh_weights crashed ({e})")
        return None
    if not isinstance(result, dict):
        return {}
    return result


def refresh_all() -> dict[str, dict]:
    """Refresh every registered bandit. Returns ``{label: weights_or_skipped}``.

    Best-effort: a single bandit's failure never aborts the rest.
    Logs one INFO summary so an operator can grep ``bandit_feedback``
    to confirm the loop is closing every analytics cycle.
    """
    summary: dict[str, dict] = {}
    n_ok = 0
    n_skip = 0
    for mod_path, label in _BANDITS:
        weights = _refresh_one(mod_path)
        if weights is None:
            summary[label] = {"_skipped": True}
            n_skip += 1
        else:
            summary[label] = weights
            n_ok += 1
            # Feed observed weights to the meta-bandit allocator so it
            # can shift exploration budget toward the bandits that are
            # actively learning. Best-effort — never fails the cycle.
            try:
                from core import meta_bandit
                meta_bandit.observe(label, weights)
            except Exception as e:
                logger.debug(f"bandit_feedback: meta_bandit.observe({label}) "
                              f"failed ({e})")

    # Compact, greppable INFO line. Per-bandit weights stay at
    # DEBUG so production logs don't get spammed every cycle.
    logger.info(
        f"bandit_feedback: refreshed {n_ok}/{len(_BANDITS)} "
        f"bandits ({n_skip} skipped)"
    )
    for label, w in summary.items():
        if w.get("_skipped"):
            continue
        # Highlight only top-3 entries to keep the log readable.
        if not w:
            continue
        try:
            top = sorted(w.items(), key=lambda kv: -float(kv[1]))[:3]
            top_str = ", ".join(f"{k}={float(v):.2f}" for k, v in top)
            logger.debug(f"bandit_feedback: {label} top -> {top_str}")
        except Exception:
            continue
    return summary
