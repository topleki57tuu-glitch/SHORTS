"""
A/B hook-length bandit (HB).

The Shorts retention curve typically has its first drop at 1.5–3.5s — the
"swipe-or-stay" decision window. Hooks shorter than 1.5s feel choppy and
get swiped; hooks longer than 3.5s feel slow and get swiped. The exact
sweet-spot depends on the niche, hook style, and audio energy.

This module bandit-picks an integer hook length bucket (in tenths of a
second, so we can hit 1.8 / 2.2 / 2.6 etc.) and records its retention
delta. Picked length is exposed via `prompt_fragment()` (LLM constrains
the first sentence to ~N words ≈ N×60/wpm seconds) and also drives
`CUT_VELOCITY_FIRST_S` for the composer's first scene clamp.

Reward = avg_view_pct(t=0..3s) - baseline. Stored per bucket; refreshed
nightly from analytics_persist.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/ab_hook_length_log.yaml")

# Bucket = tenths of a second (e.g. 18 → 1.8s).
DEFAULT_BUCKETS = [15, 18, 22, 26, 32]
DEFAULT_EPSILON = 0.25
WPM = 165   # average TTS words-per-minute → seconds × wpm/60 = word count target


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"buckets": {}, "weights": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {
            "buckets": {}, "weights": {},
        }
    except Exception:
        return {"buckets": {}, "weights": {}}


def _save_log(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


def _buckets() -> list[int]:
    raw = getattr(settings, "HOOK_LENGTH_BUCKETS", None) or DEFAULT_BUCKETS
    if isinstance(raw, str):
        raw = [int(x.strip()) for x in raw.split(",") if x.strip().isdigit()]
    return sorted({int(x) for x in raw})


def pick(*, epsilon: float = DEFAULT_EPSILON) -> int:
    """Return the chosen bucket in tenths-of-second."""
    buckets = _buckets()
    log = _load_log()
    weights = log.get("weights") or {}
    if random.random() < epsilon or not weights:
        return random.choice(buckets)
    # Greedy with smoothing.
    def _w(b: int) -> float:
        return float(weights.get(str(b), 0.5))
    return max(buckets, key=_w)


def bucket_seconds(bucket: int) -> float:
    return float(bucket) / 10.0


def record_outcome(bucket: int, *, retention_first_3s: float) -> None:
    """Credit a retention measurement (0..100) to a bucket."""
    log = _load_log()
    slot = log.setdefault("buckets", {}).setdefault(str(int(bucket)), {
        "n": 0, "retention_sum": 0.0,
    })
    slot["n"] = int(slot.get("n", 0) or 0) + 1
    slot["retention_sum"] = float(slot.get("retention_sum", 0.0) or 0.0) + float(retention_first_3s)
    slot["last_at"] = datetime.now(timezone.utc).isoformat()
    _save_log(log)


def record_choice(video_id: int, bucket: int) -> None:
    """Persist ``video_id -> bucket`` so analytics can credit retention later.

    Mirrors the contract of other bandits (``cta_optimizer.record_choice`` etc).
    The pipeline calls this right after the LLM step; the analytics
    feedback loop uses :func:`refresh_from_db` to credit retention to
    each bucket once views have accumulated.
    """
    if not bucket:
        return
    log = _load_log()
    log.setdefault("videos", {})[str(int(video_id))] = int(bucket)
    _save_log(log)


def refresh_from_db() -> int:
    """Walk the per-video bucket map, credit retention into bucket stats.

    Idempotent: each ``video_id`` is credited at most once via the
    ``credited`` set on disk. Returns the number of *new* videos
    credited in this pass. Best-effort — never raises.

    Designed to be called from :mod:`core.bandit_feedback` after the
    analytics refresh writes fresh ``avg_view_pct`` to the DB.
    """
    log = _load_log()
    by_video: dict = dict(log.get("videos") or {})
    if not by_video:
        return 0
    credited: set[str] = set(log.get("credited") or [])
    pending = [(vid_str, int(b)) for vid_str, b in by_video.items()
               if vid_str not in credited]
    if not pending:
        return 0
    try:
        from core.db import db
        from core.models import Video
        ids = [int(v) for v, _ in pending]
        with db.get_session() as s:
            rows = (s.query(Video.id, Video.avg_view_pct)
                     .filter(Video.id.in_(ids)).all())
        retentions: dict[int, float] = {}
        for vid, pct in rows:
            if pct is None:
                continue
            try:
                retentions[int(vid)] = float(pct)
            except (TypeError, ValueError):
                continue
    except Exception as e:
        logger.warning(f"ab_hook_length: db read failed ({e})")
        return 0

    n_new = 0
    for vid_str, bucket in pending:
        try:
            ret = retentions.get(int(vid_str))
        except (TypeError, ValueError):
            continue
        if ret is None:
            continue
        # Credit retention to this bucket and freeze the video as
        # "credited" so we never double-count if refresh_from_db runs
        # again later (e.g. nightly + on-demand).
        record_outcome(bucket, retention_first_3s=ret)
        credited.add(vid_str)
        n_new += 1

    if n_new:
        log = _load_log()
        log["credited"] = sorted(credited)
        _save_log(log)
        logger.info(
            f"ab_hook_length: credited {n_new} new video(s) to buckets"
        )
    return n_new


def refresh_weights() -> dict:
    """Recompute bucket weights from observed mean-retention.

    Pulls fresh credits from the DB first so the orchestrator
    (``bandit_feedback.refresh_all``) gets up-to-date weights in a
    single call. ``refresh_from_db`` is idempotent so calling it
    every cycle is safe.
    """
    try:
        refresh_from_db()
    except Exception as e:
        logger.debug(f"ab_hook_length: refresh_from_db skipped ({e})")
    log = _load_log()
    weights: dict[str, float] = {}
    means: dict[str, float] = {}
    for b, slot in (log.get("buckets") or {}).items():
        n = max(1, int(slot.get("n", 0) or 0))
        mean = float(slot.get("retention_sum", 0.0) or 0.0) / n
        means[b] = mean
    if means:
        lo = min(means.values()); hi = max(means.values()); span = max(0.01, hi - lo)
        for b, m in means.items():
            # Normalize to [0.1, 1.0] so even worst bucket gets sampled occasionally.
            weights[b] = round(0.1 + 0.9 * ((m - lo) / span), 4)
    log["weights"] = weights
    _save_log(log)
    return weights


def prompt_fragment(bucket: int) -> str:
    """LLM instruction to constrain hook length to ~N seconds."""
    secs = bucket_seconds(bucket)
    n_words = max(3, int(secs * (WPM / 60.0)))
    return (
        f"\nКРАЙНЕ ВАЖНО: первое предложение (hook) должно длиться примерно "
        f"{secs:.1f} секунды при озвучке — это {n_words}±2 слова. "
        f"Никаких вводных типа «привет», сразу удар по любопытству.\n"
    )


__all__ = ["pick", "record_outcome", "refresh_weights", "prompt_fragment",
           "bucket_seconds"]
