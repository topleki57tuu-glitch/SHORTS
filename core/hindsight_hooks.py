"""
Hindsight hook few-shot injector (IF).

Mines the channel's OWN top-retention videos and surfaces their first
sentences as few-shot examples for the next script generation. This is
a poor-man's RL-from-hindsight: the LLM sees "these openings demonstrably
worked on YOUR audience" and tends to mimic the structure (without
copying content because the new topic is different).

Selection logic:
  - Pull last N=60 published videos with retention metric.
  - Rank by `avg_view_pct` × log1p(`views`) (retention × audience scale).
  - Take top K=5, dedup near-duplicate openings via `core.text_vec`.
  - Strip personally-identifying or time-bound mentions ("вчера",
    "сегодня", names) so the LLM doesn't hallucinate dates.

The chosen examples are persisted to `data/hindsight_hooks.yaml` so the
operator can audit them, plus exposed via `prompt_fragment()` which the
generator splices into the system prompt.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger
from core.text_vec import vectorise, cosine


CACHE_PATH = Path("data/hindsight_hooks.yaml")
CACHE_TTL_HOURS = 24
DEFAULTS = {
    "top_k": 5,
    "min_retention_pct": 35.0,
    "lookback_days": 90,
    "max_chars": 140,
    "near_dup_threshold": 0.55,
}

# Strip date-bound chunks before exposing.
_STRIP_PATTERNS = [
    re.compile(r"\b(сегодня|вчера|завтра|на этой неделе|в этом году|today|yesterday|tomorrow)\b", re.I),
    re.compile(r"\b\d{4}\s*(г|год|года|year)?\b", re.I),
]


def _hook_sentence(script: str) -> str:
    if not script:
        return ""
    text = script.strip()
    # First terminal punctuation.
    m = re.search(r"^[^.!?\n]{6,200}[.!?]", text)
    if m:
        return m.group(0).strip()
    # Fall back to first line.
    return text.split("\n", 1)[0][:DEFAULTS["max_chars"]]


def _clean(s: str) -> str:
    out = s
    for rx in _STRIP_PATTERNS:
        out = rx.sub("", out)
    return re.sub(r"\s+", " ", out).strip()


def _fetch_candidates(*, lookback_days: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    out: list[dict] = []
    with db.get_session() as s:
        rows = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at >= cutoff)
            .filter(Video.script.isnot(None))
            .all()
        )
        # Materialise attrs INSIDE the session — otherwise the for-loop
        # below would trigger a lazy refresh on detached instances and
        # silently fall through to an empty pool, degrading hook quality.
        for v in rows:
            if v.avg_view_pct is None or v.avg_view_pct < DEFAULTS["min_retention_pct"]:
                continue
            hook = _hook_sentence(v.script or "")
            if not hook or len(hook) < 10:
                continue
            score = float(v.avg_view_pct) * math.log1p(float(v.views or 0))
            out.append({
                "external_id": v.external_id,
                "topic": v.topic,
                "hook": _clean(hook)[:DEFAULTS["max_chars"]],
                "retention": float(v.avg_view_pct),
                "views": int(v.views or 0),
                "score": round(score, 4),
            })
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


def _dedup(picks: list[dict], *, threshold: float) -> list[dict]:
    out: list[dict] = []
    vecs: list[dict] = []
    for p in picks:
        v = vectorise(p["hook"])
        if any(cosine(v, x) >= threshold for x in vecs):
            continue
        vecs.append(v)
        out.append(p)
    return out


def _is_cache_fresh() -> bool:
    if not CACHE_PATH.exists():
        return False
    try:
        d = yaml.safe_load(CACHE_PATH.read_text(encoding="utf-8")) or {}
        ts = d.get("generated_at")
        if not ts:
            return False
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) < timedelta(hours=CACHE_TTL_HOURS)
    except Exception:
        return False


def refresh(*, top_k: int | None = None) -> list[dict]:
    """Recompute & persist the top hindsight hooks."""
    k = int(top_k or getattr(settings, "HINDSIGHT_HOOKS_TOP_K", DEFAULTS["top_k"]))
    pool = _fetch_candidates(lookback_days=DEFAULTS["lookback_days"])
    picks = _dedup(pool, threshold=DEFAULTS["near_dup_threshold"])[:k]
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        yaml.safe_dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "picks": picks,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    logger.info(f"hindsight_hooks: refreshed {len(picks)} examples")
    return picks


def load() -> list[dict]:
    if not CACHE_PATH.exists():
        return []
    try:
        d = yaml.safe_load(CACHE_PATH.read_text(encoding="utf-8")) or {}
        return list(d.get("picks") or [])
    except Exception:
        return []


def get(*, top_k: int | None = None) -> list[dict]:
    """Public read accessor with stale-cache refresh."""
    if not _is_cache_fresh():
        try:
            return refresh(top_k=top_k)
        except Exception as e:
            logger.debug(f"hindsight_hooks: refresh failed ({e})")
    picks = load()
    if top_k:
        return picks[:top_k]
    return picks


def prompt_fragment(*, top_k: int | None = None) -> str:
    """LLM system-prompt fragment with the channel's best opening sentences."""
    if not getattr(settings, "HINDSIGHT_HOOKS_ENABLED", True):
        return ""
    picks = get(top_k=top_k)
    if not picks:
        return ""
    bullets = "\n".join(f"  • {p['hook']}" for p in picks if p.get("hook"))
    if not bullets:
        return ""
    return (
        "\nПРИМЕРЫ ХУКОВ ИЗ ЭТОГО КАНАЛА (зрители уже доказали, что эти "
        "структуры удерживают их — повтори стиль, но НЕ копируй текст):\n"
        f"{bullets}\n"
    )


__all__ = ["refresh", "get", "load", "prompt_fragment"]
