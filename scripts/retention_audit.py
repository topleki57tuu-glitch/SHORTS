"""Operator-facing audit of the retention-learning loop.

The factory already has a sophisticated learning pipeline:

  - ``core/youtube_analytics.fetch_retention`` — per-video retention %,
    avg view duration, subscribers gained.
  - ``core/retention_curve`` — per-second audience watch ratio,
    aggregated into common "danger zones" across recent videos.
  - ``core/hook_perf.refresh_weights`` — re-scores hook formulas using
    a weighted combination of retention and sub-rate.
  - ``core/retention_curve.dangerzones_prompt_fragment`` — injects
    learned danger zones back into the LLM system prompt.

Problem: this loop runs silently. When something breaks (analytics
scope revoked, danger zones stop refreshing, hook weights stop moving),
the operator has no visibility — videos still publish, just on stale
data. This script surfaces the loop's current state so it can be
spot-checked daily.

Run:
    python scripts/retention_audit.py
    python scripts/retention_audit.py --json     # for piping
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DB_PATH = ROOT / "ai_shorts_factory.db"
HOOK_PERF = ROOT / "data" / "hook_perf.yaml"
RETENTION_CURVES = ROOT / "data" / "retention_curves.yaml"


def _section(title: str) -> None:
    print(f"\n=== {title} ===")


def _load_yaml(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:
        print(f"  ERR: could not read {p.name}: {e}")
        return {}


def audit_analytics_coverage() -> dict:
    """How many published videos have analytics populated? A high
    null-rate means ``youtube_analytics.fetch_retention`` is silently
    failing — usually because the OAuth scope was revoked or the
    Analytics API quota is exhausted."""
    if not DB_PATH.exists():
        return {"error": "DB not found"}
    con = sqlite3.connect(str(DB_PATH))
    try:
        total = con.execute(
            'SELECT COUNT(*) FROM videos '
            'WHERE status="PUBLISHED" AND external_id IS NOT NULL'
        ).fetchone()[0]
        with_avd = con.execute(
            'SELECT COUNT(*) FROM videos '
            'WHERE status="PUBLISHED" AND external_id IS NOT NULL '
            'AND avg_view_pct IS NOT NULL'
        ).fetchone()[0]
        # Recent: published > 72h ago. Newer than that often legitimately
        # has no analytics yet, so we exclude them from the "should have
        # data but doesn't" red flag.
        recent_missing = con.execute(
            'SELECT id, external_id, published_at FROM videos '
            'WHERE status="PUBLISHED" AND external_id IS NOT NULL '
            'AND avg_view_pct IS NULL '
            'AND published_at < datetime("now", "-72 hours") '
            'ORDER BY published_at DESC LIMIT 5'
        ).fetchall()
        with_subs = con.execute(
            'SELECT COUNT(*), SUM(subs_gained) FROM videos '
            'WHERE status="PUBLISHED" AND subs_gained IS NOT NULL'
        ).fetchone()
        last_fetch = con.execute(
            'SELECT MAX(analytics_fetched_at) FROM videos '
            'WHERE analytics_fetched_at IS NOT NULL'
        ).fetchone()[0]
    finally:
        con.close()
    return {
        "total_published": total,
        "with_retention": with_avd,
        "coverage_pct": round(100.0 * with_avd / total, 1) if total else 0,
        "stale_missing_count": len(recent_missing),
        "stale_missing_examples": [
            {"id": r[0], "external_id": r[1], "published_at": r[2]}
            for r in recent_missing
        ],
        "with_subs_count": with_subs[0] or 0,
        "total_subs_gained": with_subs[1] or 0,
        "last_analytics_fetch": last_fetch,
    }


def audit_hook_perf() -> dict:
    """Show the current ranking + flag stale weights. The bandit only
    updates weights for formulas with ≥ MIN_SAMPLES — if every formula
    is below that threshold (small channel, slow learning) we want to
    know."""
    data = _load_yaml(HOOK_PERF)
    weights = data.get("weights") or {}
    detail = data.get("detail") or {}
    videos = data.get("videos") or {}

    ranked = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "formulas_with_weights": len(weights),
        "videos_recorded": len(videos),
        "top": [
            {
                "formula": fid,
                "weight": w,
                "retention_pct": detail.get(fid, {}).get("retention_pct"),
                "sub_rate_pct": detail.get(fid, {}).get("sub_rate_pct"),
                "n_samples": detail.get(fid, {}).get("n_samples"),
            }
            for fid, w in ranked[:5]
        ],
        "bottom": [
            {
                "formula": fid,
                "weight": w,
                "n_samples": detail.get(fid, {}).get("n_samples"),
            }
            for fid, w in ranked[-3:] if len(ranked) > 5
        ],
    }


def audit_dangerzones() -> dict:
    """What has the retention-curve learner extracted? Empty zones +
    fresh ``fetched_at`` usually means analytics scope is missing or
    no videos cross MIN_VIEWS_FOR_CURVE. Empty zones + STALE fetched
    means the scheduler isn't refreshing."""
    data = _load_yaml(RETENTION_CURVES)
    curves = data.get("curves") or {}
    zones = data.get("zones") or {}
    fetched = int(zones.get("fetched_at") or 0)
    age_h = (time.time() - fetched) / 3600.0 if fetched else None
    common = list(zones.get("common_zones") or [])

    return {
        "videos_with_curve_cached": len(curves),
        "danger_zones": [
            {"start_s": s, "end_s": e, "hits": n}
            for s, e, n in common
        ],
        "samples_aggregated": zones.get("samples"),
        "last_aggregate_age_h": round(age_h, 1) if age_h is not None else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit the retention-learning loop (analytics, danger zones, hook bandit)"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    report = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "analytics": audit_analytics_coverage(),
        "hook_perf": audit_hook_perf(),
        "dangerzones": audit_dangerzones(),
    }

    if args.json:
        print(json.dumps(report, indent=2, default=str))
        return 0

    a = report["analytics"]
    _section("Analytics coverage")
    if "error" in a:
        print(f"  ERROR: {a['error']}")
    else:
        print(f"  Published with external_id : {a['total_published']}")
        print(f"  With retention data        : {a['with_retention']} ({a['coverage_pct']}%)")
        print(f"  Last analytics fetch       : {a['last_analytics_fetch'] or 'never'}")
        print(f"  Subs gained (total)        : {a['total_subs_gained']}")
        if a["stale_missing_count"] > 0:
            print(f"\n  ⚠ {a['stale_missing_count']} video(s) published > 72h ago WITHOUT retention data:")
            for v in a["stale_missing_examples"]:
                print(f"      v{v['id']} ({v['external_id']}, published {v['published_at']})")
            print("    → check core/youtube_analytics scope; OAuth may need re-grant")

    h = report["hook_perf"]
    _section("Hook bandit state")
    print(f"  Formulas tracked     : {h['formulas_with_weights']}")
    print(f"  Videos recorded      : {h['videos_recorded']}")
    if h["top"]:
        # Detect scoring mode from the detail block — cold-start mode
        # uses retention + views (no subs yet); steady-state uses
        # retention + sub-rate. Operator wants to see which one applied.
        mode = "steady"
        if h["top"] and h["top"][0]["sub_rate_pct"] == 0:
            mode = "cold_start (0.7*retention + 0.3*views_norm)"
        else:
            mode = "steady_state (0.4*retention + 0.6*sub_rate)"
        print(f"\n  Top {min(5, len(h['top']))} formulas — mode: {mode}")
        print(f"    {'formula':<25}  weight   ret%   sub%   n")
        for r in h["top"]:
            print(f"    {r['formula']:<25}  "
                  f"{r['weight']:.3f}  {r['retention_pct'] or 0:>5.1f}  "
                  f"{r['sub_rate_pct'] or 0:>5.2f}  {r['n_samples'] or 0:>2}")

    d = report["dangerzones"]
    _section("Retention danger zones (channel-wide)")
    print(f"  Curves cached      : {d['videos_with_curve_cached']}")
    print(f"  Samples aggregated : {d['samples_aggregated'] or 0}")
    if d['last_aggregate_age_h'] is None:
        print("  Last refresh       : never")
    else:
        print(f"  Last refresh       : {d['last_aggregate_age_h']}h ago")
    if d["danger_zones"]:
        print("\n  Learned danger zones (fed back into LLM prompt):")
        for z in d["danger_zones"]:
            print(f"    {z['start_s']:>3}-{z['end_s']:>3}s — repeated in {z['hits']} video(s)")
    else:
        print("  No danger zones learned yet (need 2+ videos with same drop location).")

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
