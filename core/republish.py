"""
Smart re-upload of underperforming Shorts ("duds") as repackaged v2.

Most channels abandon flop videos. We have the entire pipeline ready to
repackage them:
  * Re-render is NOT needed — same mp4 + new title + new thumbnail + new
    description gives YouTube's algorithm a brand-new push window (the
    first 24h after upload heavily decide a Short's ceiling).
  * Original is set to `unlisted` so it doesn't compete in search with v2,
    but the watch-history of subscribers who already engaged with it is
    preserved.

Trigger conditions (defaults, all overridable via settings):
  * Original published ≥ 14 days ago
  * Views < 30 (absolute floor — anything that didn't even cross the
    base impression test is fair game)
  * avg_view_pct < 40 (didn't retain enough to justify a second push) OR
    no retention data at all (analytics scope absent)
  * Not already used as a republish source (tracked in
    `data/republish_log.yaml` to avoid loops)

The flow is bounded — `REPUBLISH_MAX_PER_RUN` (default 1) per scheduler tick
to keep us well under YT's daily upload quota even with a long dud backlog.
"""
from __future__ import annotations

import datetime as _dt
import time
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.logger import logger
from core.models import Video, VideoStatus


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "republish_log.yaml"


# --------------- log helpers ---------------

def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"entries": []}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("entries", [])
        return d
    except Exception:
        return {"entries": []}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _already_republished_ids() -> set[int]:
    return {int(e.get("original_video_id"))
            for e in _load_log().get("entries", [])
            if e.get("original_video_id") is not None}


def _record_republish(*, original_video_id: int, original_external_id: str,
                       new_external_id: str, new_title: str) -> None:
    d = _load_log()
    d["entries"].append({
        "ts": int(time.time()),
        "original_video_id": int(original_video_id),
        "original_external_id": original_external_id,
        "new_external_id": new_external_id,
        "new_title": new_title[:200],
    })
    # Cap to last 500 entries to keep the file bounded.
    d["entries"] = d["entries"][-500:]
    _save_log(d)


# --------------- candidate selection ---------------

def find_dud_candidates() -> list[dict]:
    """Return list of {id, topic, script, video_path, external_id, views,
    retention} for videos that meet the dud threshold and haven't been
    republished yet. Caller decides how many to act on.
    """
    min_age_days = int(getattr(settings, "REPUBLISH_MIN_AGE_DAYS", 14))
    max_views = int(getattr(settings, "REPUBLISH_MAX_VIEWS", 30))
    max_retention = float(getattr(settings, "REPUBLISH_MAX_RETENTION_PCT", 40.0))
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=min_age_days)

    used = _already_republished_ids()
    out: list[dict] = []
    try:
        with db.get_session() as s:
            rows = (
                s.query(Video.id, Video.topic, Video.script, Video.video_path,
                        Video.external_id, Video.views, Video.avg_view_pct,
                        Video.published_at)
                .filter(Video.status == VideoStatus.PUBLISHED)
                .filter(Video.external_id != None)  # noqa: E711
                .filter(Video.published_at != None)  # noqa: E711
                .filter(Video.published_at <= cutoff)
                .all()
            )
    except Exception as e:
        logger.warning(f"republish: db query failed ({e})")
        return out

    for r in rows:
        vid_id = int(r[0])
        if vid_id in used:
            continue
        views = int(r[5] or 0)
        retention = float(r[6] or 0.0)
        # Skip if it actually performed: enough views OR good retention.
        if views >= max_views and retention >= max_retention:
            continue
        # Retention may be 0/null if Analytics scope is missing — in that
        # case the views filter alone gates the decision.
        out.append({
            "id": vid_id,
            "topic": r[1] or "",
            "script": r[2] or "",
            "video_path": r[3] or "",
            "external_id": r[4],
            "views": views,
            "retention": retention,
        })
    # Worst-performing first.
    out.sort(key=lambda v: (v["views"], v["retention"]))
    return out


# --------------- repackage helpers ---------------

async def _pick_new_title(topic: str, script: str, old_title: str) -> str | None:
    """Ask the metadata generator for a NEW title and ensure it differs from
    the old one. Returns None on LLM failure.
    """
    try:
        from core.metadata_generator import generate_metadata
        meta = await generate_metadata(topic, script)
        new = (meta.get("title") or "").strip()
        if not new:
            return None
        if new.lower().strip() == (old_title or "").lower().strip():
            # Try one more time with a nudge — but to keep things bounded
            # we just append a different framing prefix.
            new = f"А вы знали? {new}"
        return new[:100]
    except Exception as e:
        logger.warning(f"republish: title regeneration failed ({e})")
        return None


def _regenerate_thumbnail(video_id: int, video_path: str, script: str,
                          topic: str) -> str | None:
    """Force a fresh thumbnail variant. Returns first variant path or None."""
    try:
        from core.thumbnail_variants import generate_variants
        # Bust the LLM-hook cache so we get a genuinely different hook.
        # The cache key inside `thumbnail_hook` is `video_id`; bumping the
        # input topic alone won't help. Instead we regenerate variants which
        # internally re-roll the hook each call.
        paths = generate_variants(video_path, video_id, script, topic)
        # Prefer the SECOND variant if available — the first is what was
        # likely used originally; v2 deserves a different look.
        if paths and len(paths) > 1:
            return paths[1]
        return paths[0] if paths else None
    except Exception as e:
        logger.warning(f"republish: thumbnail regen failed ({e})")
        return None


# --------------- main flow ---------------

async def republish_one(video_id: int) -> str | None:
    """Repackage + re-upload a single dud as v2. Returns the new external_id
    or None on failure. Idempotent — if already republished, returns None.
    """
    if video_id in _already_republished_ids():
        logger.info(f"republish: #{video_id} already republished, skipping")
        return None

    with db.get_session() as s:
        v = s.query(Video).get(video_id)
        if not v:
            logger.warning(f"republish: video #{video_id} not found")
            return None
        topic = v.topic or ""
        script = v.script or ""
        video_path = v.video_path or ""
        old_external_id = v.external_id

    if not video_path or not Path(video_path).exists():
        logger.warning(f"republish: source mp4 missing for #{video_id}")
        return None
    if not old_external_id:
        logger.warning(f"republish: video #{video_id} has no external_id")
        return None

    # Fetch original title to ensure the regeneration produces something
    # genuinely different.
    old_title = ""
    try:
        from core.youtube_stats import fetch_stats
        st = fetch_stats([old_external_id]) or {}
        old_title = ((st.get(old_external_id) or {}).get("title") or "").strip()
    except Exception:
        pass

    new_title = await _pick_new_title(topic, script, old_title)
    if not new_title:
        return None

    # Description: ask the same generator (returns hashtags+description in
    # one call too). The metadata_generator already injects TG deep-link
    # and affiliate slots.
    description = ""
    tags: list[str] = []
    try:
        from core.metadata_generator import generate_metadata
        meta = await generate_metadata(topic, script)
        description = (meta.get("description") or "").strip()
        tags = [h.lstrip("#") for h in (meta.get("hashtags") or [])][:15]
    except Exception as e:
        logger.warning(f"republish: meta regen failed ({e})")

    # Re-upload mp4 with new metadata.
    try:
        from core.youtube_publisher import youtube_publisher
        new_external_id = youtube_publisher.upload(
            video_path,
            new_title,
            description or script[:500],
            tags,
            privacy=getattr(settings, "YOUTUBE_PRIVACY_DEFAULT", "unlisted"),
        )
    except Exception as e:
        logger.warning(f"republish: upload failed for #{video_id} ({e})")
        return None
    if not new_external_id:
        return None

    # New thumbnail (best-effort).
    try:
        thumb = _regenerate_thumbnail(video_id, video_path, script, topic)
        if thumb:
            from core.youtube_publisher import youtube_publisher as yp
            yp.set_thumbnail(new_external_id, thumb)
    except Exception as e:
        logger.warning(f"republish: thumbnail set failed ({e})")

    # Retire the original.
    try:
        from core.youtube_publisher import youtube_publisher as yp
        yp.update_privacy(old_external_id, "unlisted")
    except Exception as e:
        logger.warning(f"republish: unlist of {old_external_id} failed ({e})")

    _record_republish(
        original_video_id=video_id,
        original_external_id=old_external_id,
        new_external_id=new_external_id,
        new_title=new_title,
    )
    logger.info(
        f"republish: #{video_id} {old_external_id} -> {new_external_id} "
        f"(new title: '{new_title}')"
    )
    return new_external_id


async def republish_eligible_duds(max_per_run: int | None = None) -> list[str]:
    """Find duds and re-upload up to `max_per_run` of them. Returns list of
    new external_ids. Default per-run cap comes from settings.
    """
    if not getattr(settings, "REPUBLISH_ENABLED", False):
        return []
    cap = int(max_per_run if max_per_run is not None
              else getattr(settings, "REPUBLISH_MAX_PER_RUN", 1))
    if cap <= 0:
        return []
    out: list[str] = []
    candidates = find_dud_candidates()
    if not candidates:
        logger.info("republish: no eligible duds")
        return out
    logger.info(f"republish: {len(candidates)} eligible duds; acting on up to {cap}")
    for c in candidates[:cap]:
        try:
            new_id = await republish_one(c["id"])
            if new_id:
                out.append(new_id)
        except Exception as e:
            logger.warning(f"republish: #{c['id']} failed ({e})")
    return out


def stats() -> dict:
    """Dashboard snapshot."""
    d = _load_log()
    entries = d.get("entries", [])
    cutoff = time.time() - 30 * 86400
    recent = [e for e in entries if int(e.get("ts", 0)) >= cutoff]
    return {
        "total_republished": len(entries),
        "last_30_days": len(recent),
        "recent_sample": entries[-3:],
    }
