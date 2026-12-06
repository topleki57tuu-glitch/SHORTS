"""
Retention Skeleton scorer — pillar audit.

Score every produced script against the 8-pillar retention framework:

    1. Hook (0–2s) opener present
    2. Pattern Interrupt enabled
    3. Open Loop in head sentences
    4. Fast Cuts configured (CUT_VELOCITY_FIRST_S ≤ 2s)
    5. Micro Conflicts injected (≥ 2 contrast connectors)
    6. Emotional Spike (≥ 3 high-charge palette words)
    7. Reveal Delay validated (payoff in last 30%)
    8. Loop Ending enabled

Each pillar resolves to 0 or 1. Total score 0..8 is persisted to
`data/retention_skeleton_log.yaml` along with the per-pillar breakdown.
After ~50 videos correlate to retention to learn which pillar moves
the needle on THIS channel.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "retention_skeleton_log.yaml"
_lock = threading.Lock()

PILLARS = [
    "hook",
    "pattern_interrupt",
    "open_loop",
    "fast_cuts",
    "micro_conflicts",
    "emotional_spike",
    "reveal_delay",
    "loop_ending",
]

# Pillars 5 & 6 thresholds.
MICRO_CONFLICT_MIN = 2
EMOTIONAL_SPIKE_MIN = 3


# --------------- pillar checks ---------------

def _check_hook(script: str, *, has_visual_hook: bool | None) -> int:
    if has_visual_hook:
        return 1
    head = " ".join(script.split(".")[:2]).strip()
    # A "hook" is short + emotional/questioning/specific.
    if not head:
        return 0
    has_question = "?" in head
    has_caps = bool(re.search(r"[A-ZА-ЯЁ]{3,}", head))
    has_number = bool(re.search(r"\d", head))
    return 1 if (has_question or has_caps or has_number) else 0


def _check_pattern_interrupt(*, enabled: bool) -> int:
    return 1 if enabled else 0


def _check_open_loop(script: str) -> int:
    try:
        from core.open_loop import has_open_loop
        return 1 if has_open_loop(script) else 0
    except Exception:
        return 0


def _check_fast_cuts(*, first_scene_s: float | None) -> int:
    if first_scene_s is None:
        return 0
    return 1 if first_scene_s <= 2.0 else 0


def _check_micro_conflicts(script: str) -> int:
    try:
        from core.micro_conflicts import CONNECTORS_RU, CONNECTORS_EN
        pool = CONNECTORS_RU + CONNECTORS_EN
        hits = sum(1 for c in pool if c.lower() in (script or "").lower())
        # Also count generic contrast markers.
        hits += len(re.findall(
            r"\b(но|однако|зато|подвох|but|however|wait)\b",
            script or "", re.IGNORECASE | re.UNICODE,
        ))
        return 1 if hits >= MICRO_CONFLICT_MIN else 0
    except Exception:
        return 0


def _check_emotional_spike(script: str) -> int:
    try:
        from core.keyword_palette import classify
        words = re.findall(r"[\wа-яё%$]+", script or "", flags=re.UNICODE)
        hi = sum(
            1 for w in words
            if classify(w) in {"warning", "win", "emphasis", "number"}
        )
        return 1 if hi >= EMOTIONAL_SPIKE_MIN else 0
    except Exception:
        return 0


def _check_reveal_delay(script: str) -> int:
    try:
        from core.reveal_delay import validate
        ok, _ = validate(script)
        return 1 if ok else 0
    except Exception:
        return 0


def _check_loop_ending(*, enabled: bool) -> int:
    return 1 if enabled else 0


# --------------- scoring ---------------

def score(
    *, script: str,
    has_visual_hook: bool | None = None,
    pattern_interrupt_on: bool = True,
    cut_velocity_first_s: float | None = 2.0,
    loop_ending_on: bool = True,
) -> dict:
    """Return {pillars: {name: 0|1}, total: int, max: 8}."""
    pillars = {
        "hook": _check_hook(script or "", has_visual_hook=has_visual_hook),
        "pattern_interrupt": _check_pattern_interrupt(enabled=pattern_interrupt_on),
        "open_loop": _check_open_loop(script or ""),
        "fast_cuts": _check_fast_cuts(first_scene_s=cut_velocity_first_s),
        "micro_conflicts": _check_micro_conflicts(script or ""),
        "emotional_spike": _check_emotional_spike(script or ""),
        "reveal_delay": _check_reveal_delay(script or ""),
        "loop_ending": _check_loop_ending(enabled=loop_ending_on),
    }
    return {"pillars": pillars, "total": sum(pillars.values()), "max": len(PILLARS)}


# --------------- persistence ---------------

def _load() -> dict:
    if not LOG_PATH.exists():
        return {"videos": {}}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("videos", {})
        return d
    except Exception as e:
        logger.warning(f"retention_skeleton: load failed ({e})")
        return {"videos": {}}


def _save(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def record(video_id: int, result: dict) -> None:
    if not video_id or not result:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = {
            "total": result.get("total"),
            "pillars": result.get("pillars"),
        }
        _save(d)


def correlate_with_retention(min_samples: int = 10) -> dict[str, float]:
    """Return per-pillar correlation with avg_view_pct across logged videos.

    Uses simple point-biserial correlation (Pearson with binary x). Skips
    pillars with fewer than `min_samples` of each class.
    """
    d = _load()
    by_video = d.get("videos") or {}
    if not by_video:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = s.query(Video.id, Video.avg_view_pct).all()
    except Exception as e:
        logger.warning(f"retention_skeleton: db query failed ({e})")
        return {}
    ret_by_id = {int(vid): float(r or 0.0) for vid, r in rows if r is not None}
    series: dict[str, list[tuple[int, float]]] = {p: [] for p in PILLARS}
    for vid_str, entry in by_video.items():
        try:
            vid = int(vid_str)
        except (TypeError, ValueError):
            continue
        ret = ret_by_id.get(vid)
        if ret is None or ret <= 0:
            continue
        for p, v in (entry.get("pillars") or {}).items():
            if p not in series:
                continue
            series[p].append((int(bool(v)), float(ret)))
    out: dict[str, float] = {}
    for p, pairs in series.items():
        if len(pairs) < min_samples:
            continue
        n1 = sum(1 for x, _ in pairs if x == 1)
        n0 = len(pairs) - n1
        if n1 < 2 or n0 < 2:
            continue
        mean_1 = sum(r for x, r in pairs if x == 1) / n1
        mean_0 = sum(r for x, r in pairs if x == 0) / n0
        all_rets = [r for _, r in pairs]
        mean = sum(all_rets) / len(all_rets)
        var = sum((r - mean) ** 2 for r in all_rets) / len(all_rets)
        sd = max(var ** 0.5, 1e-6)
        # Point-biserial: r_pb = (M1 - M0)/sd * sqrt(n1*n0/(n*(n-1)))
        n = len(pairs)
        try:
            import math
            r_pb = (mean_1 - mean_0) / sd * math.sqrt(n1 * n0 / (n * (n - 1)))
            out[p] = round(r_pb, 3)
        except Exception:
            continue
    return out
