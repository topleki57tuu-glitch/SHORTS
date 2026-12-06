"""
Channel-wide A/B experiments registry.

Different from `ab_select` (which judges N candidates *within* a single video):
this is a long-running, data-driven experiment system. You register a knob
("hook_style", "music_genre", "cta_type", …), declare its variants, and
`assign(key, video_id)` returns a variant per call. Once each variant has
gathered ≥ min_samples real videos with non-trivial views, `evaluate(key)`
ranks them by the configured metric and — if a clear winner emerges — sets
the experiment to `concluded` and pins the winner as the future default.

Storage (single YAML, `data/experiments.yaml`):
  experiments:
    cta_type_v1:
      key: "cta_type"
      variants: ["follow", "comment", "save"]
      control: "follow"
      metric: "avg_view_pct"        # any numeric column on Video
      min_samples: 5
      lift_threshold_pct: 10.0      # variant must beat control by ≥ X%
      status: "running"|"concluded"
      winner: <variant>|null
      created_at: ts
      assignments: {video_id: variant}

The framework is OPT-IN — pipeline code calls `assign()` if the relevant
experiment is registered; otherwise it falls through to its hard-coded
default. Cheap to plug in to any future knob.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
STORE_PATH = _ROOT / "data" / "experiments.yaml"
_lock = threading.Lock()


# --------------- storage ---------------

def _load() -> dict:
    if not STORE_PATH.exists():
        return {"experiments": {}}
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("experiments", {})
        return d
    except Exception as e:
        logger.warning(f"experiments: load failed ({e})")
        return {"experiments": {}}


def _save(d: dict) -> None:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(STORE_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


# --------------- public API ---------------

def register(key: str, *, variants: list[str], control: str | None = None,
             metric: str = "avg_view_pct", min_samples: int = 5,
             lift_threshold_pct: float = 10.0) -> dict:
    """Idempotently register an experiment under `key`. Re-registering with
    the same `variants` is a no-op; with different ones it logs a warning
    and leaves the existing experiment alone (pin the change as a new key
    instead, e.g. cta_type_v2).
    """
    if not key or len(variants) < 2:
        raise ValueError("experiment needs a key and ≥ 2 variants")
    if control is None:
        control = variants[0]
    if control not in variants:
        raise ValueError(f"control '{control}' not in variants {variants}")
    with _lock:
        d = _load()
        existing = d["experiments"].get(key)
        if existing:
            if list(existing.get("variants") or []) != list(variants):
                logger.warning(
                    f"experiments: key='{key}' already exists with different "
                    f"variants; leaving as-is. Use a fresh key (e.g. {key}_v2)."
                )
            return existing
        rec = {
            "key": key,
            "variants": list(variants),
            "control": control,
            "metric": metric,
            "min_samples": int(min_samples),
            "lift_threshold_pct": float(lift_threshold_pct),
            "status": "running",
            "winner": None,
            "created_at": int(time.time()),
            "assignments": {},
        }
        d["experiments"][key] = rec
        _save(d)
        logger.info(
            f"experiments: registered '{key}' variants={variants} "
            f"control={control} metric={metric}"
        )
        return rec


def assign(key: str, video_id: int | str) -> str | None:
    """Return the variant to use for this video. None if no such experiment.

    Strategy:
      * If the experiment has already concluded, always return the winner
        (the field test confirmed it; no need to keep paying control's cost).
      * Otherwise, round-robin: pick the variant with the fewest assignments
        so far, breaking ties by registration order. This keeps samples
        balanced even when the pipeline only ships sporadically.
    """
    if not key or video_id is None:
        return None
    with _lock:
        d = _load()
        rec = d["experiments"].get(key)
        if not rec:
            return None
        variants: list[str] = list(rec.get("variants") or [])
        if not variants:
            return None
        if rec.get("status") == "concluded" and rec.get("winner"):
            return str(rec["winner"])
        assignments: dict = dict(rec.get("assignments") or {})
        # Already assigned? Sticky.
        prev = assignments.get(str(video_id))
        if prev in variants:
            return prev
        counts = {v: 0 for v in variants}
        for v in assignments.values():
            if v in counts:
                counts[v] += 1
        # Min-count, then registration order.
        chosen = min(variants, key=lambda v: (counts[v], variants.index(v)))
        assignments[str(video_id)] = chosen
        rec["assignments"] = assignments
        _save(d)
        logger.info(f"experiments: '{key}' video={video_id} -> {chosen}")
        return chosen


def evaluate(key: str) -> dict:
    """Compute mean metric per variant; conclude if a clear winner emerges.

    A variant is declared the winner when:
      * each variant has ≥ min_samples assigned videos with views ≥ 50, AND
      * the best variant's mean metric beats control by ≥ lift_threshold_pct.
    """
    out = {"key": key, "status": "missing", "per_variant": {}, "winner": None}
    with _lock:
        d = _load()
        rec = d["experiments"].get(key)
    if not rec:
        return out
    out["status"] = rec.get("status", "running")
    metric = rec.get("metric", "avg_view_pct")
    variants = list(rec.get("variants") or [])
    control = rec.get("control")
    min_samples = int(rec.get("min_samples", 5))
    lift = float(rec.get("lift_threshold_pct", 10.0))
    assignments = dict(rec.get("assignments") or {})
    if not assignments:
        return out

    # Pull video metrics. We do a single query for the assigned ids.
    try:
        from core.db import db
        from core.models import Video
        ids = [int(v) for v in assignments.keys() if str(v).isdigit()]
        with db.get_session() as s:
            rows = (
                s.query(Video.id, getattr(Video, metric), Video.views)
                .filter(Video.id.in_(ids))
                .all()
            )
    except Exception as e:
        logger.warning(f"experiments: db query failed for '{key}' ({e})")
        return out

    per_variant: dict[str, list[float]] = {v: [] for v in variants}
    for vid_id, m, views in rows:
        if (views or 0) < 50:
            continue
        if m is None:
            continue
        variant = assignments.get(str(vid_id))
        if variant in per_variant:
            per_variant[variant].append(float(m))
    summary = {
        v: {"n": len(vals), "mean": (sum(vals) / len(vals)) if vals else 0.0}
        for v, vals in per_variant.items()
    }
    out["per_variant"] = summary

    # Winner test — only if ALL variants meet the sample bar.
    if any(summary[v]["n"] < min_samples for v in variants):
        return out
    ctrl_mean = summary.get(control, {}).get("mean", 0.0) or 1e-9
    best_variant = max(variants, key=lambda v: summary[v]["mean"])
    best_mean = summary[best_variant]["mean"]
    rel_lift = (best_mean - ctrl_mean) / max(abs(ctrl_mean), 1e-9) * 100.0
    out["lift_pct"] = round(rel_lift, 2)
    if best_variant != control and rel_lift >= lift:
        # Conclude.
        with _lock:
            d = _load()
            r = d["experiments"].get(key)
            if r and r.get("status") != "concluded":
                r["status"] = "concluded"
                r["winner"] = best_variant
                r["concluded_at"] = int(time.time())
                _save(d)
        out["status"] = "concluded"
        out["winner"] = best_variant
        logger.info(
            f"experiments: '{key}' CONCLUDED — winner={best_variant} "
            f"(+{rel_lift:.1f}% over control)"
        )
    return out


def tick() -> list[dict]:
    """Evaluate all running experiments; return their summaries."""
    d = _load()
    keys = [k for k, r in d.get("experiments", {}).items()
            if r.get("status") != "concluded"]
    return [evaluate(k) for k in keys]


def list_status() -> dict:
    """Dashboard snapshot of all experiments."""
    d = _load()
    out = {"experiments": []}
    for key, rec in (d.get("experiments") or {}).items():
        out["experiments"].append({
            "key": key,
            "variants": rec.get("variants"),
            "control": rec.get("control"),
            "metric": rec.get("metric"),
            "status": rec.get("status"),
            "winner": rec.get("winner"),
            "samples": len(rec.get("assignments") or {}),
        })
    return out
