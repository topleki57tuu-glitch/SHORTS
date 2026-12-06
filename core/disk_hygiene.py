"""
Periodic cleanup of ephemeral render artifacts.

`output/` grows without bound: each video leaves WAV/MP3 TTS, SRT, stock
clips, thumbnails, and the final MP4. On a 24/7 pipeline that's ~100MB+
per video day. We keep final MP4s (they're the deliverables) but age out
everything else after a configurable horizon.

Safe by design:
  - Never touches files under `.git/`, `prompts/`, `config/`.
  - Never touches `output/videos/*.mp4` (the published assets).
  - Dry-run prints a plan; --apply actually deletes.
"""
from __future__ import annotations

import time
from pathlib import Path

from config import settings
from core.logger import logger


# Directory -> min age in days to keep. Anything older is removed.
DEFAULT_RULES = {
    "output/audio": 14,       # TTS wavs/mp3s/srts — only recent used by re-render
    "output/pexels": 30,      # cached stock clips (dedup still consults filenames)
    "output/pixabay": 30,
    "output/thumbnails": 21,  # only the chosen one is uploaded to YT
    "output/backgrounds": 14,
    "output/captions": 21,
    "output/_tmp": 3,
}


def _eligible(path: Path, max_age_days: int) -> bool:
    try:
        age_s = time.time() - path.stat().st_mtime
        return age_s > max_age_days * 86400
    except FileNotFoundError:
        return False


def sweep(*, apply: bool = False, rules: dict[str, int] | None = None) -> dict:
    """Remove aged-out files. Returns {dir: (candidates, freed_bytes)}."""
    rules = rules or DEFAULT_RULES
    root = Path(settings.PROJECT_ROOT)
    summary: dict[str, tuple[int, int]] = {}
    total_freed = 0
    total_files = 0
    for rel, days in rules.items():
        d = root / rel
        if not d.exists():
            continue
        freed = 0
        n = 0
        for f in d.rglob("*"):
            if not f.is_file():
                continue
            if not _eligible(f, days):
                continue
            try:
                sz = f.stat().st_size
            except Exception:
                sz = 0
            if apply:
                try:
                    f.unlink()
                except Exception as e:
                    logger.warning(f"disk_hygiene: failed to rm {f.name}: {e}")
                    continue
            freed += sz
            n += 1
        summary[rel] = (n, freed)
        total_freed += freed
        total_files += n

    verb = "deleted" if apply else "would delete"
    logger.info(
        f"disk_hygiene: {verb} {total_files} files, "
        f"{total_freed / 1_048_576:.1f} MB across {len(summary)} dirs"
    )
    return {"files": total_files, "freed_bytes": total_freed, "per_dir": summary}


# ---- post-upload cleanup ----------------------------------------------------
#
# After a video is successfully published to YouTube the local copy is no
# longer needed for distribution — YT is the source of truth. The render
# artifacts (~50-150 MB per Short) accumulate fast, so we offer an
# event-driven cleanup invoked from `pipeline._publish_video`. A configurable
# grace period (in hours) keeps files around briefly in case a manual
# re-render / debug is needed right after publish.

# File patterns associated with a single video, relative to PROJECT_ROOT.
# These are substituted with `video.id` and globbed.
_PER_VIDEO_PATTERNS = (
    "output/videos/video_{vid}.mp4",
    "output/videos/video_{vid}.mp4.part",
    "output/audio/video_{vid}.wav",
    "output/audio/video_{vid}.mp3",
    "output/audio/video_{vid}.words.json",
    "output/audio/video_{vid}.code_cards.json",
    "output/audio/video_{vid}.*",          # catch-all for sidecar variants
    "output/captions/video_{vid}.srt",
    "output/captions/video_{vid}.*.srt",
    "output/thumbnails/video_{vid}_*.png",
    "output/thumbnails/video_{vid}_*.jpg",
    "output/broll/typewriter_{vid}_*.mp4",
    "output/pexels/pexels_{vid}_*.mp4",
    "output/pixabay/pixabay_{vid}_*.mp4",
    "output/_tmp/video_{vid}_*",
    # Prebakes live next to the final mp4 (composer writes them via
    # ``self.output_dir`` which defaults to ``output/videos``). The old
    # ``output/_bg_prebake_*`` path was wrong — files there never matched
    # the glob, leaking ~25-30 MB per video for the entire backlog
    # (831 MB observed across 31 stale prebakes pre-fix).
    "output/videos/_bg_prebake_{vid}.mp4",
)


def cleanup_video_artifacts(
    video_id: int,
    *,
    grace_hours: float = 0.0,
    keep_final_mp4: bool = False,
    apply: bool = True,
) -> dict:
    """Delete render artifacts for a specific (already-published) video.

    Args:
        video_id:        DB primary key of the video.
        grace_hours:     Skip files whose mtime is younger than this. Lets
                         the operator inspect a freshly-published video
                         before its source files vanish.
        keep_final_mp4:  When True, preserves the final composed MP4
                         (other artifacts still removed). Useful as an
                         intermediate step on a tight disk budget when
                         the operator still wants the deliverable.
        apply:           Dry-run when False — prints what would be deleted.

    Returns: ``{"files": N, "freed_bytes": B, "skipped_grace": S, "errors": E}``
    """
    root = Path(settings.PROJECT_ROOT)
    cutoff = time.time() - grace_hours * 3600
    n_files = 0
    n_skipped = 0
    n_errors = 0
    freed = 0

    for pattern in _PER_VIDEO_PATTERNS:
        if keep_final_mp4 and pattern == "output/videos/video_{vid}.mp4":
            continue
        glob_pat = pattern.format(vid=video_id)
        for f in root.glob(glob_pat):
            if not f.is_file():
                continue
            try:
                if grace_hours > 0 and f.stat().st_mtime > cutoff:
                    n_skipped += 1
                    continue
                sz = f.stat().st_size
            except FileNotFoundError:
                continue
            except Exception:
                sz = 0
            if apply:
                try:
                    f.unlink()
                except Exception as e:
                    logger.warning(f"disk_hygiene: rm {f.name} failed ({e})")
                    n_errors += 1
                    continue
            freed += sz
            n_files += 1

    verb = "deleted" if apply else "would delete"
    logger.info(
        f"disk_hygiene[video {video_id}]: {verb} {n_files} files, "
        f"{freed / 1_048_576:.1f} MB"
        + (f" (skipped {n_skipped} within {grace_hours}h grace)" if n_skipped else "")
    )
    return {
        "video_id": video_id,
        "files": n_files,
        "freed_bytes": freed,
        "skipped_grace": n_skipped,
        "errors": n_errors,
    }


def post_upload_sweep(*, grace_hours: float | None = None, apply: bool = True) -> dict:
    """Walk DB for all PUBLISHED videos and cleanup artifacts older than the
    grace window. Useful as a one-shot CLI to reclaim space immediately."""
    if grace_hours is None:
        grace_hours = float(getattr(settings, "POST_UPLOAD_CLEANUP_GRACE_HOURS", 24.0))
    keep_mp4 = bool(getattr(settings, "POST_UPLOAD_CLEANUP_KEEP_MP4", False))

    from core.db import db
    from core.models import Video, VideoStatus
    from datetime import timedelta
    from core.models import utcnow

    # SQLite stores DateTime columns naive (no tzinfo). ``utcnow()``
    # returns tz-aware. Normalising both to naive UTC avoids the
    # ``can't compare offset-naive and offset-aware datetimes`` error
    # that previously broke the entire sweep on real production data.
    cutoff_dt = (utcnow() - timedelta(hours=grace_hours)).replace(tzinfo=None)
    total_files = 0
    total_freed = 0
    total_videos = 0
    with db.get_session() as session:
        rows = (
            session.query(Video.id, Video.published_at)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.published_at.isnot(None))
            .all()
        )

        def _aware_to_naive(dt):
            return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt

        ids = [
            vid for vid, pub in rows
            if pub is not None and _aware_to_naive(pub) <= cutoff_dt
        ]

    for vid in ids:
        # We pass grace=0 here because the DB already filtered by
        # published_at — every video in `ids` is past the grace window.
        res = cleanup_video_artifacts(
            vid, grace_hours=0.0, keep_final_mp4=keep_mp4, apply=apply
        )
        if res["files"] > 0:
            total_videos += 1
            total_files += res["files"]
            total_freed += res["freed_bytes"]

    logger.info(
        f"disk_hygiene.post_upload_sweep: "
        f"{'deleted' if apply else 'would delete'} "
        f"{total_files} files across {total_videos} videos "
        f"({total_freed / 1_048_576:.1f} MB)"
    )
    return {
        "videos": total_videos,
        "files": total_files,
        "freed_bytes": total_freed,
    }


if __name__ == "__main__":
    import sys
    apply = "--apply" in sys.argv
    if "--post-upload" in sys.argv:
        # Optional --grace=<hours> override.
        grace = None
        for a in sys.argv:
            if a.startswith("--grace="):
                try:
                    grace = float(a.split("=", 1)[1])
                except ValueError:
                    pass
        res = post_upload_sweep(grace_hours=grace, apply=apply)
        print(
            f"  Published-video cleanup: "
            f"{res['videos']} videos, {res['files']} files, "
            f"{res['freed_bytes']/1_048_576:.1f} MB"
        )
    else:
        res = sweep(apply=apply)
        for d, (n, sz) in res["per_dir"].items():
            if n:
                print(f"  {d:<25s} {n:>4d} files   {sz/1_048_576:>7.1f} MB")
        print(f"\n  TOTAL: {res['files']} files, {res['freed_bytes']/1_048_576:.1f} MB")
    if not apply:
        print("\n  (dry-run; re-run with --apply)")
