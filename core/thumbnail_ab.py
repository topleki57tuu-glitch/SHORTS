"""
Thumbnail re-roll for underperforming videos.

We already generate 3 thumbnail variants (a/b/c) per video and pick `a` as
primary at upload time. After publish we watch the CTR signal from YouTube
Analytics; if it underperforms, swap to the next variant via
`youtube_publisher.set_thumbnail()`.

Note on CTR signal: YouTube only exposes `cardClickRate` (info-card clicks)
per video for channels under monetization threshold — real thumbnail-CTR is
private. We use it as a proxy: low card-click rate strongly correlates with
low thumbnail engagement. If `impressions` (`cardImpressions`) is too small,
we skip — too noisy to act on.

State is kept in `data/thumbnail_ab_state.json` (per-video swap count + last
timestamp) to avoid flip-flopping.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from core.db import db
from core.logger import logger
from core.models import Video


STATE_FILE = settings.PROJECT_ROOT / "data" / "thumbnail_ab_state.json"
THUMBS_ROOT = settings.PROJECT_ROOT / "output" / "thumbnails"

# Tuning.
MIN_AGE_H = 4.0                  # don't swap before 4h — give YT time to expose
MAX_AGE_H = 36.0                 # too late to bother after a day and a half
MIN_IMPRESSIONS = 200            # below this, signal too noisy
CTR_THRESHOLD = 0.02             # < 2% click-rate is underperforming
SWAP_GAP_HOURS = 6.0             # at least 6h between swaps on the same video
MAX_SWAPS_PER_VIDEO = 2          # a/b/c -> two re-rolls possible


def _load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _hours_since(dt) -> float:
    if not dt:
        return 0.0
    try:
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
    except Exception:
        return 0.0


def _next_variant_path(video_id: int, used_letters: list[str]) -> tuple[str, str] | None:
    """Return (letter, path) of the next unused thumbnail variant, or None."""
    d = THUMBS_ROOT / str(video_id)
    if not d.exists():
        return None
    for letter in ("a", "b", "c"):
        if letter in used_letters:
            continue
        p = d / f"{letter}.jpg"
        if p.exists():
            return letter, str(p)
    return None


async def maybe_reroll_thumbnails() -> dict:
    """Find low-CTR videos and swap to the next thumbnail variant."""
    summary = {"checked": 0, "swapped": 0, "skipped_no_signal": 0, "skipped_capped": 0}

    # Pull persisted analytics from our DB (refresh_video_analytics writes them).
    with db.get_session() as s:
        rows = s.query(
            Video.id, Video.external_id, Video.impressions, Video.ctr,
            Video.published_at,
        ).filter(Video.external_id.isnot(None)).filter(Video.published_at.isnot(None)).all()

    state = _load_state()
    now = time.time()

    for vid, eid, imps, ctr, published_at in rows:
        age = _hours_since(published_at)
        if age < MIN_AGE_H or age > MAX_AGE_H:
            continue
        imps = int(imps or 0)
        ctr_v = float(ctr or 0.0)
        if imps < MIN_IMPRESSIONS:
            summary["skipped_no_signal"] += 1
            continue

        summary["checked"] += 1
        if ctr_v >= CTR_THRESHOLD:
            continue   # performing OK, leave it alone

        # Check per-video swap budget.
        vid_state = state.get(str(vid), {"swaps": 0, "used_letters": ["a"]})
        swaps = int(vid_state.get("swaps", 0))
        used = list(vid_state.get("used_letters") or ["a"])
        last_ts = float(vid_state.get("last_swap_ts", 0))
        if swaps >= MAX_SWAPS_PER_VIDEO:
            summary["skipped_capped"] += 1
            continue
        if (now - last_ts) / 3600 < SWAP_GAP_HOURS:
            summary["skipped_capped"] += 1
            continue

        nxt = _next_variant_path(vid, used)
        if not nxt:
            continue
        letter, path = nxt

        # Swap on YT.
        try:
            from core.youtube_publisher import youtube_publisher
            ok = youtube_publisher.set_thumbnail(eid, path)
        except Exception as e:
            logger.warning(f"thumbnail_ab: set_thumbnail crash for {eid}: {e}")
            ok = False
        if not ok:
            continue

        used.append(letter)
        state[str(vid)] = {
            "swaps": swaps + 1,
            "used_letters": used,
            "last_swap_ts": now,
        }
        _save_state(state)
        summary["swapped"] += 1
        logger.info(
            f"thumbnail_ab: video {vid} (CTR={ctr_v*100:.2f}% on {imps} imps "
            f"@ {age:.1f}h) -> swapped to variant '{letter}'"
        )

    logger.info(f"thumbnail_ab cycle: {summary}")
    return summary
