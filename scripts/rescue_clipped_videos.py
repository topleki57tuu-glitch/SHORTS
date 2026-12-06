"""
One-shot rescue for videos quarantined by Quality Gate due to
audio clipping (peak / true-peak overshoot).

Why: between 25-26 May 2026 every publish attempt failed with
``audio clipping (peak=-0.4dBFS)`` / ``true-peak clipping``. The
fix in ``core.audio_finalizer`` only protects FUTURE encodes; the
existing ``.mp4`` files in ``output/quarantine/<video_id>/`` are
still over the QG ceiling. This script:

  1. Finds every ``Video`` row with ``status=FAILED`` whose video
     file is present on disk (typically under ``output/quarantine/``).
  2. Applies ``audio_finalizer.apply_final_limiter`` in-place.
  3. Re-runs ``quality_gate.check_video``.
  4. If QG now passes → flips status back to ``COMPLETED`` and
     enqueues a fresh ``publish`` task so the next pipeline tick
     uploads the rescued file.
  5. Skips videos whose file is missing or whose QG still fails
     (manual intervention only).

Idempotent: rerunning it on already-rescued videos no-ops, since
they're no longer ``FAILED``.

Usage:
    python -m scripts.rescue_clipped_videos          # dry-run
    python -m scripts.rescue_clipped_videos --apply  # actually rescue
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Make ``core.*`` importable when run via ``python scripts/...``.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.logger import logger
from core.models import Task, Video, VideoStatus


def _file_for(video) -> Path | None:
    """Resolve the on-disk file for a Video row."""
    if video.video_path and Path(video.video_path).exists():
        return Path(video.video_path)
    # Fallback: standard quarantine layout.
    qpath = (Path("output") / "quarantine" / str(video.id)
             / f"video_{video.id}.mp4")
    return qpath if qpath.exists() else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                     help="Actually rescue. Without it the script is dry-run.")
    args = ap.parse_args()

    from core.audio_finalizer import apply_final_limiter
    from core.quality_gate import validate as check_video

    rescued, skipped_missing, still_failed = [], [], []

    with db.get_session() as s:
        failed = (s.query(Video)
                   .filter(Video.status == VideoStatus.FAILED)
                   .order_by(Video.id.desc())
                   .all())
        if not failed:
            print("No FAILED videos in DB. Nothing to do.")
            return 0

        print(f"Found {len(failed)} FAILED videos. Inspecting...\n")

        for v in failed:
            vid = v.id
            f = _file_for(v)
            if not f:
                skipped_missing.append(vid)
                print(f"  [skip]    video {vid}: file missing")
                continue
            print(f"  [check]   video {vid}: {f}")

            if not args.apply:
                # Dry-run: just report the QG result without touching the file.
                ok, why = check_video(str(f))
                if ok:
                    print(f"            already passes QG → would re-publish")
                    rescued.append(vid)
                else:
                    print(f"            QG still fails: {why}")
                    still_failed.append((vid, why))
                continue

            # Apply limiter in-place. apply_final_limiter is fail-safe:
            # on any error the original file is left untouched.
            applied = apply_final_limiter(f)
            ok, why = check_video(str(f))
            if ok:
                v.status = VideoStatus.COMPLETED
                # Enqueue a fresh publish task so the next scheduler
                # tick picks this video up. Use the same shape the
                # pipeline already understands.
                s.add(Task(task_type="publish", video_id=vid, status="pending"))
                rescued.append(vid)
                print(f"            ✓ rescued (limiter_applied={applied}); "
                       f"status → COMPLETED, publish task queued")
            else:
                still_failed.append((vid, why))
                print(f"            ✗ QG still fails: {why}")

        if args.apply:
            s.commit()

    print()
    print(f"Rescued:           {len(rescued)} {rescued}")
    print(f"Still failing QG:  {len(still_failed)}")
    for vid, why in still_failed:
        print(f"  video {vid}: {why}")
    print(f"File missing:      {len(skipped_missing)} {skipped_missing}")
    if not args.apply:
        print("\nDRY RUN. Re-run with --apply to rescue.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
