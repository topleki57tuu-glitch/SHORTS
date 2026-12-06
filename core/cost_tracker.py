"""
Per-video cost & quota tracking.

Every external API call attributable to a single video is recorded into
`data/cost_log.yaml` so we can compute:
  - cost per video (USD estimate)
  - cost per 1k views (using analytics_persist data)
  - daily / weekly burn
  - quota proximity (YouTube Data API limits, OpenAI rate, etc.)

Mechanism: the pipeline sets the "current video" via `set_current_video`
at the start of `generate_full`; each tracked call (LLM, TTS, DALL-E,
YouTube quota) reads that ambient video_id via a contextvars-backed
function so we don't have to thread `video_id` through every call site.

Pricing is intentionally pessimistic and module-local — adjust to taste
in `PRICING`. Mock or unmeasured calls record `0.0` USD but still log
the unit count so we can spot volume changes.
"""
from __future__ import annotations

import contextvars
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "cost_log.yaml"
_lock = threading.Lock()
MAX_LOG_ENTRIES = 5000

# USD per unit, updated 2024-Q4 list prices. Override in env-time monkeypatch
# from a calibration script if needed.
PRICING: dict[str, float] = {
    # Per 1k tokens.
    "llm_in_per_1k":  0.00015,   # gpt-4o-mini input
    "llm_out_per_1k": 0.00060,   # gpt-4o-mini output
    # Per character.
    "tts_gemini_per_char": 0.0,        # AI Studio: free tier — placeholder
    "tts_edge_per_char":   0.0,        # Microsoft Edge TTS — free
    # Per image.
    "image_dalle_per_unit": 0.040,     # 1024x1024 standard
    # YouTube Data API: cost expressed in QUOTA UNITS (not USD); 10k/day default.
    "yt_quota_unit_usd": 0.0,          # quota is hard-capped, not billed
}


# Ambient current video id (best-effort, set by pipeline). contextvars works
# across asyncio tasks; thread-local fallback covers sync code paths.
_current_video: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "_cost_current_video", default=None,
)


def set_current_video(video_id: int | None) -> None:
    _current_video.set(int(video_id) if video_id is not None else None)


def get_current_video() -> int | None:
    try:
        return _current_video.get()
    except LookupError:
        return None


# ------------- storage -------------

def _load() -> dict:
    if not LOG_PATH.exists():
        return {"entries": []}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("entries", [])
        return d
    except Exception as e:
        logger.warning(f"cost_tracker: load failed ({e})")
        return {"entries": []}


def _save(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if len(d.get("entries") or []) > MAX_LOG_ENTRIES:
        d["entries"] = d["entries"][-MAX_LOG_ENTRIES:]
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def _append(entry: dict) -> None:
    with _lock:
        d = _load()
        d["entries"].append(entry)
        _save(d)


# ------------- public trackers -------------

def track_llm(
    *, prompt_tokens: int = 0, completion_tokens: int = 0,
    model: str = "", video_id: int | None = None,
) -> float:
    """Record one LLM call. Returns the USD estimate."""
    vid = video_id if video_id is not None else get_current_video()
    in_k = max(0, int(prompt_tokens or 0)) / 1000.0
    out_k = max(0, int(completion_tokens or 0)) / 1000.0
    usd = (
        in_k * PRICING["llm_in_per_1k"]
        + out_k * PRICING["llm_out_per_1k"]
    )
    _append({
        "ts": int(time.time()),
        "video_id": vid,
        "kind": "llm",
        "model": model,
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
        "usd": round(usd, 6),
    })
    return usd


def track_tts(
    *, chars: int, provider: str = "gemini", video_id: int | None = None,
) -> float:
    vid = video_id if video_id is not None else get_current_video()
    chars = max(0, int(chars or 0))
    rate = PRICING.get(f"tts_{provider}_per_char", 0.0)
    usd = chars * rate
    _append({
        "ts": int(time.time()),
        "video_id": vid,
        "kind": "tts",
        "provider": provider,
        "chars": chars,
        "usd": round(usd, 6),
    })
    return usd


def track_image(
    *, n: int = 1, provider: str = "dalle", video_id: int | None = None,
) -> float:
    vid = video_id if video_id is not None else get_current_video()
    n = max(0, int(n or 0))
    usd = n * PRICING.get(f"image_{provider}_per_unit", 0.0)
    _append({
        "ts": int(time.time()),
        "video_id": vid,
        "kind": "image",
        "provider": provider,
        "n": n,
        "usd": round(usd, 6),
    })
    return usd


def track_youtube_quota(
    *, units: int, op: str = "", video_id: int | None = None,
) -> float:
    vid = video_id if video_id is not None else get_current_video()
    units = max(0, int(units or 0))
    usd = units * PRICING.get("yt_quota_unit_usd", 0.0)
    _append({
        "ts": int(time.time()),
        "video_id": vid,
        "kind": "youtube_quota",
        "op": op,
        "units": units,
        "usd": round(usd, 6),
    })
    return usd


# ------------- summaries -------------

def summary(*, days: int = 7) -> dict:
    """Aggregate spend over the last `days` for the dashboard."""
    cutoff = int(time.time() - days * 86400)
    d = _load()
    entries = [e for e in (d.get("entries") or []) if int(e.get("ts", 0)) >= cutoff]
    total_usd = round(sum(float(e.get("usd", 0.0)) for e in entries), 4)
    by_kind: dict[str, dict] = {}
    by_video: dict[int, dict] = {}
    yt_units = 0
    for e in entries:
        k = e.get("kind", "?")
        slot = by_kind.setdefault(k, {"usd": 0.0, "calls": 0, "units": 0})
        slot["usd"] += float(e.get("usd", 0.0))
        slot["calls"] += 1
        if k == "youtube_quota":
            yt_units += int(e.get("units", 0) or 0)
        vid = e.get("video_id")
        if vid is not None:
            try:
                vid_i = int(vid)
            except (TypeError, ValueError):
                continue
            v = by_video.setdefault(vid_i, {"usd": 0.0, "calls": 0})
            v["usd"] += float(e.get("usd", 0.0))
            v["calls"] += 1
    # Round.
    for slot in by_kind.values():
        slot["usd"] = round(slot["usd"], 4)
    avg_per_video = (
        round(total_usd / len(by_video), 4) if by_video else 0.0
    )
    return {
        "window_days": days,
        "total_usd": total_usd,
        "by_kind": by_kind,
        "youtube_quota_units": yt_units,
        "videos_tracked": len(by_video),
        "avg_usd_per_video": avg_per_video,
        "by_video": {
            k: {"usd": round(v["usd"], 4), "calls": v["calls"]}
            for k, v in by_video.items()
        },
    }


def daily_burn(*, days: int = 14) -> list[dict]:
    """Per-day USD totals (oldest first), useful for trend charts."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff_ts = int(cutoff.timestamp())
    d = _load()
    buckets: dict[str, float] = {}
    for e in d.get("entries") or []:
        ts = int(e.get("ts", 0))
        if ts < cutoff_ts:
            continue
        day = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        buckets[day] = buckets.get(day, 0.0) + float(e.get("usd", 0.0))
    return [{"day": d, "usd": round(u, 4)}
            for d, u in sorted(buckets.items())]


def cost_per_1k_views() -> dict:
    """Cross-reference per-video cost with analytics views (best-effort)."""
    s = summary(days=90)
    by_video = s.get("by_video") or {}
    if not by_video:
        return {"per_1k_views_usd": 0.0, "n_videos": 0}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as ses:
            rows = ses.query(Video.id, Video.views).filter(
                Video.id.in_(list(by_video.keys()))
            ).all()
        views_by_id = {int(vid): int(v or 0) for vid, v in rows}
    except Exception as e:
        logger.debug(f"cost_tracker: views lookup failed ({e})")
        return {"per_1k_views_usd": 0.0, "n_videos": len(by_video)}
    total_views = sum(views_by_id.values())
    total_usd = sum(v["usd"] for v in by_video.values())
    if total_views <= 0:
        return {"per_1k_views_usd": 0.0, "n_videos": len(by_video),
                "total_usd": round(total_usd, 4)}
    return {
        "per_1k_views_usd": round(total_usd / (total_views / 1000.0), 4),
        "n_videos": len(by_video),
        "total_usd": round(total_usd, 4),
        "total_views": total_views,
    }
