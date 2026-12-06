"""
Predictive view-count model (IE).

A hands-off, pure-Python regressor that predicts a video's 24h views
from cheap-to-compute features:

  - **niche_avg_views**: rolling 28d mean views for the same `format_type`.
  - **hook_length_score**: A/B-bandit weight of the picked hook bucket.
  - **trend_momentum**: from `core.trend_nowcast.score(topic)`.
  - **dedup_novelty**: 1 − max similarity to past topics
    (`core.dedup_topic.find_duplicates`).
  - **persona_strength**: 1 if persona enabled else 0.

The model is a closed-form least-squares fit on history, refit nightly.
We intentionally do NOT pull in numpy/sklearn — the math is 5×5 normal
equations solved with a tiny Gauss-Jordan; perfectly accurate at this
scale, and keeps the dependency surface flat.

Predicted views are **directional** (helps rank queued topics, surface
duds), not a guarantee.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger


WEIGHTS_PATH = Path("data/view_predictor_weights.yaml")
DEFAULTS = {"min_history": 20, "lookback_days": 90}
FEATURE_NAMES = [
    "bias", "niche_avg_views", "hook_length_score",
    "trend_momentum", "dedup_novelty", "persona_strength",
]


# -------------------------- linear algebra --------------------------

def _solve(A: list[list[float]], b: list[float]) -> list[float] | None:
    """Solve Ax=b for square A via Gauss-Jordan. Returns None on singular."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        # Pivot.
        piv = col
        for r in range(col + 1, n):
            if abs(M[r][col]) > abs(M[piv][col]):
                piv = r
        if abs(M[piv][col]) < 1e-12:
            return None
        if piv != col:
            M[col], M[piv] = M[piv], M[col]
        # Normalise.
        pv = M[col][col]
        M[col] = [x / pv for x in M[col]]
        for r in range(n):
            if r == col:
                continue
            f = M[r][col]
            if f == 0:
                continue
            M[r] = [a - f * b for a, b in zip(M[r], M[col])]
    return [row[-1] for row in M]


def _fit_lsq(X: list[list[float]], y: list[float]) -> list[float] | None:
    """Closed-form OLS: w = (X'X)^-1 X' y."""
    n = len(X[0])
    XtX = [[0.0] * n for _ in range(n)]
    Xty = [0.0] * n
    for row, yi in zip(X, y):
        for i in range(n):
            Xty[i] += row[i] * yi
            for j in range(n):
                XtX[i][j] += row[i] * row[j]
    return _solve(XtX, Xty)


# -------------------------- features --------------------------

def _niche_avg_views(format_type: str | None, *, lookback_days: int = 28) -> float:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    with db.get_session() as s:
        q = s.query(Video.views).filter(Video.published_at >= cutoff).filter(
            Video.status == VideoStatus.PUBLISHED
        )
        if format_type:
            q = q.filter(Video.format_type == format_type)
        rows = [int(r[0] or 0) for r in q.all()]
    return float(mean(rows)) if rows else 0.0


def _hook_score(bucket: int | None) -> float:
    if not bucket:
        return 0.5
    try:
        from core.ab_hook_length import _load_log
        weights = (_load_log() or {}).get("weights") or {}
        return float(weights.get(str(int(bucket)), 0.5))
    except Exception:
        return 0.5


def _trend_momentum(topic: str) -> float:
    try:
        from core.trend_nowcast import score
        return float(score(topic).get("momentum", 0.0))
    except Exception:
        return 0.0


def _dedup_novelty(topic: str) -> float:
    try:
        from core.dedup_topic import find_duplicates
        matches = find_duplicates(topic, top_k=1)
        if not matches:
            return 1.0
        return max(0.0, 1.0 - float(matches[0]["sim"]))
    except Exception:
        return 1.0


def _persona_strength() -> float:
    return 1.0 if getattr(settings, "PERSONA_ENABLED", True) else 0.0


def featurise(*, topic: str, format_type: str | None = None,
              hook_bucket: int | None = None) -> list[float]:
    return [
        1.0,                                # bias
        _niche_avg_views(format_type),
        _hook_score(hook_bucket),
        _trend_momentum(topic),
        _dedup_novelty(topic),
        _persona_strength(),
    ]


# -------------------------- training / inference --------------------------

def _gather_history(*, lookback_days: int) -> tuple[list[list[float]], list[float]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    with db.get_session() as s:
        # Query only the columns we need — returns tuples, which are
        # safe to iterate after the session closes (no lazy-refresh).
        rows = (
            s.query(Video.views, Video.format_type)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .all()
        )
    X: list[list[float]] = []
    y: list[float] = []
    for views, format_type in rows:
        if not views or views <= 0:
            continue
        feats = [
            1.0,
            float(_niche_avg_views(format_type)),
            0.5,            # hook score not stored historically — neutral
            0.0,            # trend momentum past — unknowable now
            1.0,            # treat past topics as max novel for fitting
            _persona_strength(),
        ]
        X.append(feats)
        y.append(float(views))
    return X, y


def fit() -> dict | None:
    """Refit the model & persist weights."""
    X, y = _gather_history(lookback_days=DEFAULTS["lookback_days"])
    if len(X) < DEFAULTS["min_history"]:
        logger.debug(f"view_predictor: only {len(X)} rows — skipping fit")
        return None
    w = _fit_lsq(X, y)
    if w is None:
        logger.warning("view_predictor: singular matrix; skipping fit")
        return None
    payload = {
        "fit_at": datetime.now(timezone.utc).isoformat(),
        "n_train": len(X),
        "feature_names": FEATURE_NAMES,
        "weights": [round(x, 4) for x in w],
    }
    WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEIGHTS_PATH.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    logger.info(f"view_predictor: fit on {len(X)} videos")
    return payload


def _load_weights() -> list[float] | None:
    if not WEIGHTS_PATH.exists():
        return None
    try:
        d = yaml.safe_load(WEIGHTS_PATH.read_text(encoding="utf-8")) or {}
        w = d.get("weights")
        if isinstance(w, list) and len(w) == len(FEATURE_NAMES):
            return [float(x) for x in w]
    except Exception:
        return None
    return None


def predict(*, topic: str, format_type: str | None = None,
            hook_bucket: int | None = None) -> float:
    """Return predicted 24h views (≥0). Falls back to niche average if no fit."""
    w = _load_weights()
    feats = featurise(topic=topic, format_type=format_type, hook_bucket=hook_bucket)
    if w is None:
        return max(0.0, feats[1])   # niche average
    return max(0.0, sum(a * b for a, b in zip(w, feats)))


__all__ = ["fit", "predict", "featurise", "FEATURE_NAMES"]
