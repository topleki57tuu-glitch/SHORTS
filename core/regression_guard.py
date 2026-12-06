"""
Regression guard — detect retention regressions caused by config changes.

Pairs ``config_journal`` (which config produced which video) with
analytics persisted on the ``Video`` row (``avg_view_pct``) to answer:

    "Is the most-recent config materially worse than the previous one?"

Algorithm
---------
1. Read the journal -> map ``video_id -> config_hash``.
2. Group videos by hash; for each hash, average ``avg_view_pct``
   across all videos that already have analytics (skip ``None``).
3. Find the *current* hash (most recent journal entry) and the
   *previous* hash (the most recent hash before that, which differs
   from current).
4. If the current cohort has at least :data:`MIN_VIDEOS_PER_COHORT`
   measured videos AND its mean retention is at least
   :data:`REGRESSION_DROP_RATIO` lower than the previous cohort,
   raise a regression flag.

Why this design?
----------------
* No DB schema change — leverages the analytics column we already
  refresh via :mod:`core.analytics_persist`.
* Symmetric to the bandit feedback loop (TODO #4) — both consume
  ``avg_view_pct`` so they stay in sync without extra plumbing.
* No automatic revert here. The guard *reports*; a human / CLI does
  the actual rollback. Auto-revert on a noisy signal would do more
  damage than good.

Tunables
--------
``MIN_VIDEOS_PER_COHORT``  — guard against single-video noise (3 by default).
``REGRESSION_DROP_RATIO``  — fractional drop threshold (0.20 = 20%).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from core.logger import logger
from core import config_journal


MIN_VIDEOS_PER_COHORT = 3
REGRESSION_DROP_RATIO = 0.20

# Tiered response thresholds. Each tier requires both a deeper drop
# AND a larger cohort to fire — we only escalate when evidence gets
# stronger. Order matters: hard_pause checks are evaluated before
# soft_revert in :func:`_classify`.
SOFT_REVERT_DROP_RATIO = 0.35
SOFT_REVERT_MIN_VIDEOS = 5
HARD_PAUSE_DROP_RATIO = 0.50
HARD_PAUSE_MIN_VIDEOS = 5
HARD_PAUSE_DURATION_S = 6 * 3600   # how long publishes are deferred


@dataclass
class CohortStats:
    """Per-config-hash retention summary."""
    hash: str
    videos: list[int] = field(default_factory=list)
    measured: list[float] = field(default_factory=list)
    mean: float = 0.0


@dataclass
class GuardReport:
    """Outcome of one ``evaluate()`` call."""
    ok: bool
    detail: str = ""
    current: CohortStats | None = None
    previous: CohortStats | None = None
    drop_ratio: float = 0.0
    changed_keys: list[str] = field(default_factory=list)
    # severity ∈ {"ok", "alert", "soft_revert", "hard_pause"} — drives
    # what ``apply_action`` actually does. ``ok`` and ``alert`` are
    # observability-only; the latter two trigger recovery.
    severity: str = "ok"


# ─── Helpers ────────────────────────────────────────────────────────────────

def _videos_avg_view_pct(video_ids: Iterable[int]) -> dict[int, float]:
    """Pull ``avg_view_pct`` for the given video IDs. None values dropped."""
    out: dict[int, float] = {}
    if not video_ids:
        return out
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            ids = list(video_ids)
            rows = (s.query(Video.id, Video.avg_view_pct)
                     .filter(Video.id.in_(ids)).all())
            for vid, pct in rows:
                if pct is None:
                    continue
                try:
                    out[int(vid)] = float(pct)
                except (TypeError, ValueError):
                    continue
    except Exception as e:
        logger.debug(f"regression_guard: db query failed ({e})")
    return out


def _build_cohort(h: str, video_ids: Iterable[int],
                   measured: dict[int, float]) -> CohortStats:
    cohort = CohortStats(hash=h, videos=list(video_ids))
    cohort.measured = [measured[v] for v in cohort.videos if v in measured]
    cohort.mean = (sum(cohort.measured) / len(cohort.measured)
                   if cohort.measured else 0.0)
    return cohort


# ─── Public API ─────────────────────────────────────────────────────────────

def evaluate() -> GuardReport:
    """Run the regression check. Always returns a report.

    The report's ``ok`` is True unless we have evidence of a real
    regression. Pure-data guard: never raises, never mutates state.
    """
    # 1. Map video_id -> hash, last-write-wins (a video is only
    # rendered with one config; iter_entries keeps order).
    vid_to_hash: dict[int, str] = {}
    hash_order: list[str] = []
    for e in config_journal.iter_entries():
        try:
            vid = int(e["video_id"])
            h = str(e["hash"])
        except (KeyError, TypeError, ValueError):
            continue
        vid_to_hash[vid] = h
        if h not in hash_order:
            hash_order.append(h)

    if len(hash_order) < 2:
        return GuardReport(
            ok=True,
            detail=("not enough config history yet "
                    f"({len(hash_order)} distinct hash(es))"),
        )

    # 2. Identify current vs previous hash. Walk *backwards* so a
    # journal where the same hash repeats still ends on the latest
    # observation.
    current_hash: str | None = None
    prev_hash: str | None = None
    for h in reversed(hash_order):
        if current_hash is None:
            current_hash = h
        elif h != current_hash:
            prev_hash = h
            break
    if current_hash is None or prev_hash is None:
        return GuardReport(ok=True, detail="single config hash observed")

    cur_vids = [vid for vid, h in vid_to_hash.items() if h == current_hash]
    prev_vids = [vid for vid, h in vid_to_hash.items() if h == prev_hash]
    measured = _videos_avg_view_pct(cur_vids + prev_vids)

    cur = _build_cohort(current_hash, cur_vids, measured)
    prv = _build_cohort(prev_hash, prev_vids, measured)

    if len(cur.measured) < MIN_VIDEOS_PER_COHORT:
        return GuardReport(
            ok=True, current=cur, previous=prv,
            detail=(f"current cohort has only {len(cur.measured)} measured "
                    f"video(s); need >= {MIN_VIDEOS_PER_COHORT}"),
        )
    if len(prv.measured) < MIN_VIDEOS_PER_COHORT:
        return GuardReport(
            ok=True, current=cur, previous=prv,
            detail=(f"previous cohort has only {len(prv.measured)} measured "
                    f"video(s); cannot compare"),
        )

    if prv.mean <= 0:
        return GuardReport(
            ok=True, current=cur, previous=prv,
            detail="previous cohort mean is zero — skip ratio check",
        )

    drop = (prv.mean - cur.mean) / prv.mean
    diff = config_journal.diff_last_two() or {}
    changed = list(diff.get("changed") or [])

    if drop < REGRESSION_DROP_RATIO:
        return GuardReport(
            ok=True, severity="ok",
            current=cur, previous=prv, drop_ratio=drop,
            changed_keys=changed,
            detail=(f"retention stable: {prv.mean:.1f}% -> {cur.mean:.1f}% "
                    f"(drop {drop*100:.1f}% < "
                    f"{REGRESSION_DROP_RATIO*100:.0f}% threshold)"),
        )
    # Classify severity. Order matters — most severe first so a 60%
    # drop with 5+ videos lands on hard_pause, not soft_revert.
    n_cur = len(cur.measured)
    if drop >= HARD_PAUSE_DROP_RATIO and n_cur >= HARD_PAUSE_MIN_VIDEOS:
        sev = "hard_pause"
    elif drop >= SOFT_REVERT_DROP_RATIO and n_cur >= SOFT_REVERT_MIN_VIDEOS:
        sev = "soft_revert"
    else:
        sev = "alert"
    return GuardReport(
        ok=False, severity=sev,
        detail=(f"retention dropped {drop*100:.1f}%: "
                f"{prv.mean:.1f}% -> {cur.mean:.1f}% "
                f"(prev={prev_hash}, curr={current_hash}, "
                f"changed={','.join(changed) or 'unknown'}); "
                f"severity={sev}"),
        current=cur, previous=prv, drop_ratio=drop,
        changed_keys=changed,
    )


def log_evaluation(*, auto_apply: bool = True) -> GuardReport:
    """Run :func:`evaluate`, log the verdict, optionally execute the
    associated recovery action.

    Designed to be called from the same place we refresh analytics
    (currently :mod:`core.analytics_persist`). Soft-fails so it can't
    break the analytics refresh.

    ``auto_apply`` defaults to True: when severity escalates to
    ``soft_revert`` or ``hard_pause`` the corresponding recovery is
    executed immediately. Passed-through to :func:`apply_action`.
    """
    try:
        report = evaluate()
    except Exception as e:
        logger.warning(f"regression_guard: evaluate crashed ({e})")
        return GuardReport(ok=True, detail=f"crash: {e}")

    if not report.ok:
        logger.warning(f"regression_guard: REGRESSION — {report.detail}")
    else:
        logger.info(f"regression_guard: ok — {report.detail}")
    if auto_apply and report.severity in ("soft_revert", "hard_pause"):
        try:
            apply_action(report)
        except Exception as e:
            logger.warning(f"regression_guard: apply_action failed ({e})")
    return report


# ─── Recovery actions ───────────────────────────────────────────────────────
#
# Layout: every action writes a single line to
# ``data/regression_guard_actions.jsonl`` so post-mortem analysis can
# replay the decisions chronologically. The action FILES (env override,
# pause sentinel) are kept beside the audit log under ``data/`` so a
# clean ``rm -r data/`` resets the whole guard state without touching
# real config.

import json as _json
import time as _time
from pathlib import Path as _Path


_ROOT = _Path(__file__).resolve().parent.parent
_DATA_DIR = _ROOT / "data"
_ACTIONS_LOG = _DATA_DIR / "regression_guard_actions.jsonl"
_PAUSE_FILE = _DATA_DIR / "regression_pause_until.txt"
_ENV_ROLLBACK = _ROOT / ".env.rollback"


def _fmt_env_value(v) -> str:
    """Render a Python value the same way ``os.environ`` would expect.

    Mirrors :mod:`scripts.revert_config`; kept duplicated (instead of
    cross-imported) so importing ``regression_guard`` doesn't drag in
    the CLI's argparse / sys.exit code.
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return str(v)


def _audit(action: str, payload: dict) -> None:
    """Append a single JSON line to the action audit log.

    Best-effort — disk errors must NOT propagate; otherwise a missing
    parent dir could break the entire analytics refresh.
    """
    try:
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = _json.dumps(
            {"ts": int(_time.time()), "action": action, **payload},
            ensure_ascii=False, sort_keys=True,
        )
        with _ACTIONS_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception as e:
        logger.debug(f"regression_guard: audit write failed ({e})")


def apply_action(report: GuardReport) -> dict:
    """Execute the recovery action implied by ``report.severity``.

    Returns ``{action, detail}`` describing what was done. Idempotent
    for hard_pause (re-extends the deadline). Idempotent for
    soft_revert (overwrites the file with the same content).
    """
    if report.severity == "soft_revert":
        # Write env overrides restoring the previous-cohort values.
        prev = (report.current and report.previous) and \
               (report.previous.hash != report.current.hash)
        diff = config_journal.diff_last_two() or {}
        prev_snap = diff.get("prev_snapshot") or {}
        curr_snap = diff.get("curr_snapshot") or {}
        lines = []
        for k in sorted(report.changed_keys or []):
            prev_v = prev_snap.get(k)
            curr_v = curr_snap.get(k)
            if prev_v is None and curr_v is None:
                continue
            lines.append(f"{k}={_fmt_env_value(prev_v)}")
        if not lines:
            return {"action": "soft_revert_noop",
                    "detail": "no changed keys to revert"}
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
            _ENV_ROLLBACK.write_text("\n".join(lines) + "\n",
                                       encoding="utf-8")
        except Exception as e:
            logger.warning(f"regression_guard: write .env.rollback failed ({e})")
            return {"action": "soft_revert_failed", "error": str(e)}
        logger.warning(
            f"regression_guard: SOFT-REVERT written to "
            f"{_ENV_ROLLBACK.name} ({len(lines)} key(s))"
        )
        _audit("soft_revert", {
            "drop_ratio": report.drop_ratio,
            "changed_keys": report.changed_keys,
            "env_file": str(_ENV_ROLLBACK),
            "lines": lines,
        })
        return {"action": "soft_revert", "env_file": str(_ENV_ROLLBACK),
                "lines": lines}

    if report.severity == "hard_pause":
        until = int(_time.time()) + HARD_PAUSE_DURATION_S
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
            _PAUSE_FILE.write_text(str(until), encoding="utf-8")
        except Exception as e:
            logger.warning(f"regression_guard: write pause-file failed ({e})")
            return {"action": "hard_pause_failed", "error": str(e)}
        logger.error(
            f"regression_guard: HARD-PAUSE publishes for "
            f"{HARD_PAUSE_DURATION_S//3600}h "
            f"(until ts={until}) — drop {report.drop_ratio*100:.1f}%"
        )
        _audit("hard_pause", {
            "drop_ratio": report.drop_ratio,
            "changed_keys": report.changed_keys,
            "pause_until": until,
        })
        return {"action": "hard_pause", "pause_until": until}

    return {"action": "noop", "severity": report.severity}


def is_publish_paused(*, now_ts: int | None = None) -> tuple[bool, int]:
    """Return ``(paused, seconds_remaining)`` for the publish pipeline.

    Pipeline's publish task checks this BEFORE uploading to YouTube. A
    paused state means we keep rendering (cheap) but defer publishing
    (the part that hurts the channel signal when retention is bad).
    Once the pause file's timestamp passes we treat ourselves as
    un-paused without requiring manual cleanup.
    """
    if not _PAUSE_FILE.exists():
        return (False, 0)
    try:
        until = int(_PAUSE_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return (False, 0)
    now = int(now_ts if now_ts is not None else _time.time())
    if now >= until:
        # Auto-cleanup so a stale pause from a fixed config doesn't
        # silently keep blocking publishes after the storm passed.
        try:
            _PAUSE_FILE.unlink()
        except Exception:
            pass
        return (False, 0)
    return (True, until - now)


def clear_pause() -> bool:
    """Manually clear the publish pause. Returns True if anything was removed."""
    if not _PAUSE_FILE.exists():
        return False
    try:
        _PAUSE_FILE.unlink()
        _audit("pause_cleared", {})
        return True
    except Exception:
        return False


def consume_rollback_at_startup() -> dict:
    """Auto-apply ``.env.rollback`` to ``.env`` if present.

    Called once from ``main.py`` at process start, BEFORE pydantic-settings
    reads ``.env``. The flow:

      1. If ``.env.rollback`` doesn't exist → no-op.
      2. Parse its ``KEY=value`` lines.
      3. For each key, replace the line in ``.env`` (or append if absent).
      4. Archive the rollback file as ``.env.rollback.applied-<ts>`` so
         it's not re-applied on the next watchdog respawn.
      5. Audit + return ``{"applied": [keys...], "archived": path}``.

    Failure-safe: a malformed ``.env.rollback`` leaves both files
    untouched and the function returns an empty result. Operator can
    delete the file manually.
    """
    if not _ENV_ROLLBACK.exists():
        return {"applied": [], "note": "no rollback file"}

    env_file = _ROOT / ".env"
    try:
        rollback_lines = [ln for ln in
                          _ENV_ROLLBACK.read_text(encoding="utf-8").splitlines()
                          if ln.strip() and not ln.lstrip().startswith("#")
                          and "=" in ln]
    except Exception as e:
        logger.warning(f"regression_guard: cannot read .env.rollback ({e})")
        return {"applied": [], "error": str(e)}

    if not rollback_lines:
        return {"applied": [], "note": "rollback file empty"}

    rollback_kv: dict[str, str] = {}
    for ln in rollback_lines:
        k, _, v = ln.partition("=")
        rollback_kv[k.strip()] = v.strip()

    # Splice into existing .env: replace existing keys, append new ones.
    try:
        if env_file.exists():
            existing = env_file.read_text(encoding="utf-8").splitlines()
        else:
            existing = []
    except Exception as e:
        logger.warning(f"regression_guard: cannot read .env ({e})")
        return {"applied": [], "error": str(e)}

    seen: set[str] = set()
    new_lines: list[str] = []
    for ln in existing:
        if "=" in ln and not ln.lstrip().startswith("#"):
            k = ln.split("=", 1)[0].strip()
            if k in rollback_kv:
                new_lines.append(f"{k}={rollback_kv[k]}")
                seen.add(k)
                continue
        new_lines.append(ln)
    # Append keys that weren't in .env yet, prefaced with a comment so
    # the operator can see when they appeared.
    pending = [k for k in rollback_kv if k not in seen]
    if pending:
        new_lines.append("")
        new_lines.append(
            f"# Auto-applied from .env.rollback at "
            f"{_time.strftime('%Y-%m-%d %H:%M:%S', _time.localtime())}"
        )
        for k in pending:
            new_lines.append(f"{k}={rollback_kv[k]}")

    try:
        env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    except Exception as e:
        logger.warning(f"regression_guard: cannot write .env ({e})")
        return {"applied": [], "error": str(e)}

    # Archive so we never re-apply.
    archive = _ROOT / f".env.rollback.applied-{int(_time.time())}"
    try:
        _ENV_ROLLBACK.rename(archive)
    except Exception as e:
        logger.debug(f"regression_guard: archive rename failed ({e})")
        try:
            _ENV_ROLLBACK.unlink()
        except Exception:
            pass

    logger.warning(
        f"regression_guard: AUTO-APPLIED rollback "
        f"({len(rollback_kv)} key(s)): {sorted(rollback_kv.keys())}"
    )
    _audit("rollback_consumed", {
        "keys": sorted(rollback_kv.keys()),
        "archive": str(archive),
    })
    return {"applied": sorted(rollback_kv.keys()), "archive": str(archive)}
