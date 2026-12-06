"""
Title A/B swap for underperforming videos.

We already generate 3 distinct title variants for every script in
`metadata_generator.generate_metadata`. After publishing, we keep them in a
sidecar file `data/title_variants/<video_id>.json` along with the current
variant index. A scheduler job runs every hour: for each video published
1-12h ago, compare its views to the channel's median for the same age; if
it lands in the bottom third, swap the YT title to the next variant via
`videos().update()`.

YouTube has no hard cap on title edits but does limit frequency in practice.
We hard-cap at 2 swaps per video (=test up to 3 titles) and 3h between swaps.
"""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from config import settings
from core.db import db
from core.logger import logger
from core.models import Video


VARIANTS_DIR = settings.PROJECT_ROOT / "data" / "title_variants"
STATE_FILE = settings.PROJECT_ROOT / "data" / "title_ab_state.json"

# Tuning knobs.
SWAP_AFTER_MIN_AGE_H = 1.0      # don't swap before this much time passed
SWAP_BEFORE_MAX_AGE_H = 18.0    # too late to matter after this
MIN_VIEWS_FOR_SIGNAL = 30       # below this views, just noise
SWAP_GAP_HOURS = 3.0            # wait this long between swaps of same video
MAX_SWAPS_PER_VIDEO = 2         # cap so we don't churn forever
BOTTOM_QUANTILE = 0.40          # swap if below 40% percentile of peers


def save_variants(video_id: int, variants: list[str]) -> None:
    """Persist title variants for a video alongside the current index (0)."""
    if not variants:
        return
    VARIANTS_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "variants": [str(v).strip()[:90] for v in variants if str(v).strip()],
        "current_idx": 0,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    (VARIANTS_DIR / f"{video_id}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _load_variants(video_id: int) -> dict | None:
    p = VARIANTS_DIR / f"{video_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_variants_state(video_id: int, data: dict) -> None:
    p = VARIANTS_DIR / f"{video_id}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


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


def _update_yt_title(external_id: str, new_title: str) -> bool:
    """Patch the title via YouTube Data API. Returns True on success."""
    try:
        from core.youtube_publisher import youtube_publisher
        service = youtube_publisher._get_service()
        # Need to fetch existing snippet first (the API requires categoryId etc).
        cur = service.videos().list(part="snippet", id=external_id).execute()
        items = cur.get("items", [])
        if not items:
            logger.warning(f"title_ab: video {external_id} not found on YT")
            return False
        snippet = items[0]["snippet"]
        snippet["title"] = new_title
        # categoryId is required on update; preserved from snippet automatically.
        service.videos().update(
            part="snippet",
            body={"id": external_id, "snippet": snippet},
        ).execute()
        logger.info(f"title_ab: updated {external_id} title -> {new_title!r}")
        return True
    except Exception as e:
        logger.warning(f"title_ab: YT update failed for {external_id}: {e}")
        return False


def _peer_views_by_age(videos: list[dict], age_h: float, window: float = 6.0) -> list[int]:
    """Return view counts of peer videos with a similar age (±window hours)."""
    return [
        int(v.get("views") or 0)
        for v in videos
        if v.get("views") is not None and abs(v.get("age_h", 0.0) - age_h) <= window
    ]


async def maybe_swap_titles() -> dict:
    """Iterate recently-published videos; swap title if underperforming."""
    summary = {"checked": 0, "swapped": 0, "skipped_low_age": 0, "skipped_capped": 0}

    # Snapshot all published videos for the percentile comparison.
    with db.get_session() as s:
        rows = s.query(
            Video.id, Video.external_id, Video.views, Video.published_at, Video.topic
        ).filter(Video.external_id.isnot(None)).filter(Video.published_at.isnot(None)).all()
    snapshot = [
        {"id": r[0], "external_id": r[1], "views": int(r[2] or 0),
         "published_at": r[3], "age_h": _hours_since(r[3]), "topic": r[4]}
        for r in rows
    ]

    state = _load_state()
    now = time.time()

    for v in snapshot:
        # Only candidates in our age window.
        if v["age_h"] < SWAP_AFTER_MIN_AGE_H or v["age_h"] > SWAP_BEFORE_MAX_AGE_H:
            summary["skipped_low_age"] += 1
            continue
        if v["views"] < MIN_VIEWS_FOR_SIGNAL:
            summary["skipped_low_age"] += 1
            continue

        data = _load_variants(v["id"])
        if not data:
            continue
        variants = data.get("variants") or []
        idx = int(data.get("current_idx", 0))
        if idx + 1 >= len(variants):
            continue  # already on last variant

        vid_state = state.get(str(v["id"]), {})
        swaps = int(vid_state.get("swaps", 0))
        last_ts = float(vid_state.get("last_swap_ts", 0))
        if swaps >= MAX_SWAPS_PER_VIDEO:
            summary["skipped_capped"] += 1
            continue
        if (now - last_ts) / 3600 < SWAP_GAP_HOURS:
            summary["skipped_capped"] += 1
            continue

        # Compare against peers of similar age.
        peer_views = _peer_views_by_age(snapshot, v["age_h"])
        if len(peer_views) < 3:
            # Not enough comparison data yet; skip silently.
            continue
        peer_views.sort()
        cutoff = peer_views[max(0, int(len(peer_views) * BOTTOM_QUANTILE) - 1)]
        summary["checked"] += 1
        if v["views"] >= cutoff:
            continue  # performing OK, don't touch

        # Swap to next variant.
        next_idx = idx + 1
        new_title = variants[next_idx]
        if not _update_yt_title(v["external_id"], new_title):
            continue
        data["current_idx"] = next_idx
        _save_variants_state(v["id"], data)
        state[str(v["id"])] = {
            "swaps": swaps + 1, "last_swap_ts": now, "last_idx": next_idx
        }
        _save_state(state)
        summary["swapped"] += 1
        logger.info(
            f"title_ab: video {v['id']} ({v['views']} views @ {v['age_h']:.1f}h, "
            f"peers median={statistics.median(peer_views):.0f}, cutoff={cutoff}) "
            f"-> swap to variant {next_idx}"
        )

    logger.info(f"title_ab cycle: {summary}")
    return summary
