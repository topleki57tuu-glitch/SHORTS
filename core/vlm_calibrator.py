"""
Self-calibrating per-bucket VLM threshold.

The static ``VLM_JUDGE_BLOCK_THRESHOLD=0.4`` works only when the
score distribution is similar across niches. In reality gpt-4o-mini
is systematically harsher on technical / scientific content (it can't
verify claims, so it caveats with lower confidence) and looser on
entertainment / lifestyle. With a single static threshold we'd
quarantine 10-15% of perfectly good tech-shorts.

This module learns the threshold per ``format_type`` (educational /
entertainment / tutorial / etc.) by tracking the rolling score
distribution and setting the block threshold at the **5th percentile**
of historical scores in that bucket — i.e. only quarantine videos
that score lower than 95% of past videos in the same format.

Cold-start: until a bucket has ``MIN_SAMPLES`` measured videos we
fall back to the global static threshold so behaviour stays
deterministic.

Storage: ``data/vlm_calibration.yaml``::

    buckets:
      educational:
        scores: [0.62, 0.71, 0.55, ...]  # rolling window, last 100
        n_samples: 47
        p5_threshold: 0.41
        last_updated_at: "2026-05-26T12:34:56Z"
      entertainment:
        ...
    global:
      static_threshold: 0.4   # operator-set ceiling

The threshold returned by :func:`threshold_for` is::

    max(static_floor, p5_threshold)        # conservative blend

so the calibration NEVER ends up looser than what the operator
configured — it can only **tighten** when a bucket trends high. If
the operator wants stricter discipline, raise the static value and
the calibrator respects it.

Wired into ``postcompose_qa.evaluate`` so it transparently replaces
the static read of ``VLM_JUDGE_BLOCK_THRESHOLD``.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from core.logger import logger


# ─── Tunables ──────────────────────────────────────────────────────────────

MIN_SAMPLES = 10           # cold-start gate: need ≥10 videos per bucket
ROLLING_WINDOW = 100       # only the last N scores feed the percentile
PERCENTILE = 5             # block the bottom N% of historical scores
GLOBAL_BUCKET = "global"   # unbucketed fallback


# ─── Storage ───────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parent.parent
_PATH = _ROOT / "data" / "vlm_calibration.yaml"
_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict:
    if not _PATH.exists():
        return {"buckets": {}, "updated_at": None}
    try:
        d = yaml.safe_load(_PATH.read_text(encoding="utf-8")) or {}
    except Exception as e:
        logger.warning(f"vlm_calibrator: load failed ({e})")
        return {"buckets": {}, "updated_at": None}
    d.setdefault("buckets", {})
    return d


def _save(d: dict) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        _PATH.write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False),
                         encoding="utf-8")
    except Exception as e:
        logger.warning(f"vlm_calibrator: save failed ({e})")


# ─── Math ──────────────────────────────────────────────────────────────────

def _percentile(xs: list[float], pct: float) -> float:
    """Linear-interpolation percentile, no numpy dep.

    Returns 0.0 on empty input (caller handles cold-start separately).
    """
    if not xs:
        return 0.0
    s = sorted(xs)
    if len(s) == 1:
        return float(s[0])
    k = (pct / 100.0) * (len(s) - 1)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return float(s[f])
    return float(s[f] + (s[c] - s[f]) * (k - f))


# ─── Public API ────────────────────────────────────────────────────────────

def record_score(*, score: float, bucket: str | None = None) -> None:
    """Append a freshly-observed VLM score to the rolling distribution.

    Called from ``postcompose_qa`` after every successful VLM judge
    call. ``bucket`` is the video's ``format_type`` (or any string —
    we don't validate); ``None`` falls back to ``"global"``.

    Idempotency: scores are append-only; we don't dedupe per video,
    on the assumption that re-runs are rare and the rolling window
    tolerates duplicates statistically.
    """
    if not (0.0 <= score <= 1.0):
        return
    bkt = (bucket or GLOBAL_BUCKET).lower().strip() or GLOBAL_BUCKET

    with _lock:
        d = _load()
        b = d["buckets"].setdefault(bkt, {
            "scores": [], "n_samples": 0,
            "p5_threshold": None, "last_updated_at": None,
        })
        scores = list(b.get("scores") or [])
        scores.append(float(score))
        # Keep rolling window — old scores from a prior config era
        # would otherwise drag the percentile.
        if len(scores) > ROLLING_WINDOW:
            scores = scores[-ROLLING_WINDOW:]
        b["scores"] = scores
        b["n_samples"] = len(scores)

        if len(scores) >= MIN_SAMPLES:
            b["p5_threshold"] = round(_percentile(scores, PERCENTILE), 3)
        else:
            b["p5_threshold"] = None
        b["last_updated_at"] = _now_iso()
        d["updated_at"] = _now_iso()
        _save(d)


def threshold_for(bucket: str | None = None) -> float:
    """Return the *active* block threshold for the given bucket.

    Resolution order:

    1. ``VLM_JUDGE_BLOCK_THRESHOLD`` from settings — this is the
       operator-configured **floor**. The calibrator never goes
       below it, so an operator who explicitly raises this value
       gets stricter behaviour as expected.
    2. If the bucket has ≥``MIN_SAMPLES`` measured scores, use the
       max of (static floor, calibrated p5).
    3. Otherwise fall back to the static value.

    Always returns a float in ``[0.0, 1.0]``.
    """
    static_floor = 0.0
    try:
        from config import settings
        static_floor = float(getattr(settings, "VLM_JUDGE_BLOCK_THRESHOLD", 0.0))
    except Exception:
        pass
    static_floor = max(0.0, min(1.0, static_floor))

    bkt = (bucket or GLOBAL_BUCKET).lower().strip() or GLOBAL_BUCKET
    d = _load()
    b = (d.get("buckets") or {}).get(bkt) or {}
    n = int(b.get("n_samples") or 0)
    p5 = b.get("p5_threshold")

    if n >= MIN_SAMPLES and p5 is not None:
        return max(static_floor, float(p5))
    return static_floor


def stats() -> dict:
    """Snapshot of every bucket — used by the dashboard /api/self-healing
    endpoint and the operator runbook."""
    d = _load()
    out: dict = {"buckets": {}, "updated_at": d.get("updated_at")}
    for name, b in (d.get("buckets") or {}).items():
        scores = b.get("scores") or []
        out["buckets"][name] = {
            "n_samples": int(b.get("n_samples") or len(scores)),
            "p5_threshold": b.get("p5_threshold"),
            "mean": round(sum(scores) / len(scores), 3) if scores else None,
            "min": round(min(scores), 3) if scores else None,
            "max": round(max(scores), 3) if scores else None,
            "last_updated_at": b.get("last_updated_at"),
        }
    return out


__all__ = ["record_score", "threshold_for", "stats",
           "MIN_SAMPLES", "ROLLING_WINDOW", "PERCENTILE"]
