"""Post-generation script quality scorer + retry decision.

The pipeline already has an aggressive injection chain
(``hook_duel``, ``mid_cliff``, ``reveal_delay``, ``micro_conflicts``,
``open_loop``) that *attempts* to fix structural retention problems in
a freshly-generated script. But the injections aren't 100% reliable:
sometimes the LLM script is so generic that even the best mid-cliff
phrase can't save the rhythm, and we still ship with the warnings:

    cliffhanger: only 1/2 cliffhangers found — mid-roll retention at risk
    mid_hook: no reset phrase detected — viewers likely to bail at 8-12s

Until now those warnings were observability-only — the video still went
to compose & publish unchanged. This module flips that: after the FULL
injection chain runs (so we score the corrected script, not the raw
draft), we compute a single ``score`` in ``[0.0, 1.0]``. If it's below
the configured threshold AND we haven't hit ``max_retries`` yet, the
caller should regenerate the script with a different ``hook_style``.

Cheap: scoring is pure regex / string ops, no LLM call. Worst-case
retry cost: ~30s per regeneration (vs. ~10 minutes of compose) — so
catching one bad script before render saves more time than running
the auditor on every video combined.
"""
from __future__ import annotations

import re
from typing import Any

from core.cliffhanger import validate as _cliff_validate
from core.mid_hook import validate as _mid_validate
from core.logger import logger


# Weights chosen so a script that passes BOTH cliffhanger and mid-hook
# scores 1.0. A complete failure on both scores 0.0. Partial failures
# distribute proportionally so the threshold is intuitive: 0.5 = "pass
# at least one of the two retention guards".
_W_CLIFF = 0.5
_W_MID_HOOK = 0.5

# Soft length sanity — scripts under ~120 chars almost never satisfy
# either guard, regardless of LLM creativity. We treat them as a hard
# fail so the caller doesn't waste a retry slot trying to fix a
# fundamentally truncated draft.
_MIN_SCRIPT_CHARS = 120


def score(script: str, *, target_duration_s: float = 30.0) -> dict[str, Any]:
    """Return ``{score, reasons, details}`` for a freshly-generated script.

    ``score`` ∈ [0, 1]. Higher is better. ``reasons`` is a list of
    short human-readable strings describing what failed; empty when
    the script passed all guards.
    """
    if not script or len(script.strip()) < _MIN_SCRIPT_CHARS:
        return {
            "score": 0.0,
            "reasons": [f"script_too_short (<{_MIN_SCRIPT_CHARS} chars)"],
            "details": {"length": len(script or "")},
        }

    cliff = _cliff_validate(script, target_duration_s=target_duration_s)
    mid = _mid_validate(script, target_duration_s=target_duration_s)

    cliff_ok = bool(cliff.get("ok"))
    mid_ok = bool(mid.get("ok"))

    s = (_W_CLIFF if cliff_ok else 0.0) + (_W_MID_HOOK if mid_ok else 0.0)

    reasons: list[str] = []
    if not cliff_ok and cliff.get("expected", 0) > 0:
        reasons.append(
            f"cliffhanger_weak (got {cliff.get('count', 0)}/"
            f"{cliff.get('expected', 0)})"
        )
    if not mid_ok and mid.get("required"):
        reasons.append("mid_hook_missing")

    return {
        "score": round(s, 3),
        "reasons": reasons,
        "details": {"cliffhanger": cliff, "mid_hook": mid},
    }


# Hook-style rotation ladder. Each retry uses the NEXT style. Order
# matters — we go from "most curiosity-baiting" downwards, since the
# top-of-funnel viewers are who we lose most often. Rotating gives the
# generator a different prompt seed which usually produces a different
# beat structure (the actual driver of cliffhanger placement).
_HOOK_STYLE_LADDER = (
    "shocking",     # default in our config
    "question",     # "Знал ли ты что..."
    "curiosity",    # "Сейчас покажу..."
    "list",         # "Топ-3 причины..."
    "story",        # narrative open
)


def next_hook_style(current: str | None) -> str:
    """Pick the next hook style in the rotation ladder.

    Falls through to ``"curiosity"`` (a known-safe default) if the
    current style isn't on the ladder. Wraps at the end so retry #5
    starts over from ``"shocking"`` — but in practice we cap at 2-3
    retries, so wrap-around is just defensive.
    """
    cur = (current or "").strip().lower()
    if cur in _HOOK_STYLE_LADDER:
        idx = _HOOK_STYLE_LADDER.index(cur)
        return _HOOK_STYLE_LADDER[(idx + 1) % len(_HOOK_STYLE_LADDER)]
    return "curiosity"


def should_retry(
    script: str,
    *,
    target_duration_s: float = 30.0,
    threshold: float = 0.5,
    retries_done: int = 0,
    max_retries: int = 2,
) -> tuple[bool, dict[str, Any]]:
    """Combine ``score()`` + retry budget into a single decision.

    Returns ``(retry, info)`` where ``info`` is the full ``score()``
    payload extended with ``threshold`` and ``retries_done`` so the
    caller can log a single line covering the whole decision.
    """
    info = score(script, target_duration_s=target_duration_s)
    info["threshold"] = threshold
    info["retries_done"] = retries_done
    info["max_retries"] = max_retries

    if info["score"] >= threshold:
        return False, info
    if retries_done >= max_retries:
        logger.info(
            f"script_quality: score={info['score']} below {threshold} but "
            f"retry budget exhausted ({retries_done}/{max_retries}) — "
            f"shipping anyway"
        )
        return False, info
    return True, info
