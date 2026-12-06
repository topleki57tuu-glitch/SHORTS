"""List and (optionally) clean up zombie GENERATING videos + orphan tasks.

Two failure shapes after a crash / force-stop:

1. **Stale GENERATING videos** — left over from a crashed compose(). The
   topic is locked (dedup blocks a re-run) and the row sits forever.
2. **Orphan generate tasks** — ``in_progress`` / ``pending`` Tasks whose
   referenced ``Video`` row was deleted. Schedulers will keep trying to
   resume them indefinitely.

Both are handled here. Pipeline startup also auto-runs a stale-video
sweep (``Pipeline._reset_zombie_videos``); this script is the manual
operator hook for everything else.

Usage::

    python scripts/zombie_videos.py                     # list only (read-only)
    python scripts/zombie_videos.py --reset             # mark stale videos FAILED
    python scripts/zombie_videos.py --reset --tasks     # also fail orphan tasks
    python scripts/zombie_videos.py --stale-min 30      # custom staleness window
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Task, Video, VideoStatus


STALE_AFTER_MIN = 120  # generating for > 2h with no progress = zombie


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true",
                    help="Mark stale GENERATING videos as FAILED")
    ap.add_argument("--tasks", action="store_true",
                    help="Also fail orphan generate tasks whose video row is gone")
    ap.add_argument("--stale-min", type=int, default=STALE_AFTER_MIN,
                    help=f"Minutes of inactivity to qualify as stale "
                         f"(default {STALE_AFTER_MIN})")
    args = ap.parse_args()

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=args.stale_min)
    s = db.SessionLocal()
    try:
        rows = (
            s.query(
                Video.id, Video.topic, Video.status,
                Video.created_at, Video.updated_at,
                Video.audio_path, Video.video_path,
            )
            .filter(Video.status == VideoStatus.GENERATING)
            .order_by(Video.id.desc())
            .all()
        )
        print(f"Found {len(rows)} videos in GENERATING/PROCESSING status\n")

        zombies = []
        for vid, topic, status, created, updated, ap_, vp_ in rows:
            updated_dt = updated.replace(tzinfo=timezone.utc) if updated and updated.tzinfo is None else updated
            stale = updated_dt and updated_dt < cutoff
            marker = "ZOMBIE" if stale else "alive "
            age_min = int((datetime.now(timezone.utc) - updated_dt).total_seconds() / 60) if updated_dt else "?"
            t = (topic or "")[:50]
            has_audio = "Y" if ap_ else "n"
            has_video = "Y" if vp_ else "n"
            print(f"  [{marker}] #{vid:>4}  age={age_min}min  audio={has_audio} video={has_video}  topic={t!r}")
            if stale:
                zombies.append(vid)

        print(f"\nStale (>{args.stale_min}min idle): {len(zombies)}")

        if args.reset and zombies:
            for vid in zombies:
                v = s.query(Video).filter(Video.id == vid).first()
                if v is not None:
                    v.status = VideoStatus.FAILED
            s.commit()
            print(f"Reset {len(zombies)} zombies to FAILED. Topics can now be re-attempted.")
        elif zombies:
            print("Re-run with --reset to mark them as FAILED.")

        # Orphan-task pass: in_progress / pending generate tasks whose
        # ``video_id`` no longer exists. These hang the scheduler.
        if args.tasks:
            orphans = []
            tasks = (
                s.query(Task)
                .filter(Task.task_type == "generate")
                .filter(Task.status.in_(["in_progress", "pending"]))
                .all()
            )
            for t in tasks:
                if t.video_id and s.query(Video).get(t.video_id) is None:
                    orphans.append(t.id)
                    if args.reset:
                        t.status = "failed"
                        t.error_message = (t.error_message or "") + " | cleanup: orphan video_id"
            if args.reset and orphans:
                s.commit()
            verb = "Failed" if args.reset else "Would fail"
            print(f"\nOrphan generate tasks: {len(orphans)} ({verb})")
            if orphans and not args.reset:
                print("  Re-run with --reset --tasks to apply.")
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
