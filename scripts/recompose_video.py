"""Re-trigger pipeline compose for an existing video.

Use case: a video was rendered with a broken word-alignment sidecar
(see ElevenLabs truncation bug fixed in tts_service.py May 2026), so
the karaoke + word-driven overlays are mostly missing. We don't want
to pay TTS cost again — just delete the bad sidecar + stale MP4 and
let the pipeline daemon re-compose using Whisper alignment of the
existing audio.

Usage:
    python scripts/recompose_video.py --video 119
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Video, Task, VideoStatus


def utcnow_naive() -> datetime:
    """Naive UTC datetime — matches what the rest of the codebase stores."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--video", type=int, required=True,
                   help="video.id to recompose")
    p.add_argument("--keep-sidecar", action="store_true",
                   help="don't delete the .words.json sidecar (default: delete)")
    args = p.parse_args()

    vid = args.video
    project = Path(__file__).resolve().parent.parent
    audio_path = project / "output" / "audio" / f"video_{vid}.wav"
    sidecar = project / "output" / "audio" / f"video_{vid}.words.json"
    mp4 = project / "output" / "videos" / f"video_{vid}.mp4"

    print(f"=== recompose video {vid} ===")
    if not audio_path.exists():
        print(f"[ERR] audio not found: {audio_path}")
        return 2
    print(f"  audio:    {audio_path} ({audio_path.stat().st_size // 1024} KB) ✓")

    # 1. Delete the sidecar so transcribe_words falls back to Whisper.
    if sidecar.exists() and not args.keep_sidecar:
        sidecar.unlink()
        print(f"  sidecar:  deleted {sidecar.name}")
    elif sidecar.exists():
        print(f"  sidecar:  KEPT (--keep-sidecar)")
    else:
        print(f"  sidecar:  (already absent)")

    # 2. Delete stale MP4 so the resume-path forces a fresh compose.
    if mp4.exists():
        size_mb = mp4.stat().st_size // (1024 * 1024)
        mp4.unlink()
        print(f"  mp4:      deleted {mp4.name} ({size_mb} MB)")
    else:
        print(f"  mp4:      (already absent)")

    # 3. Reset DB row + enqueue a fresh "generate" task.
    with db.get_session() as s:
        v = s.query(Video).filter_by(id=vid).first()
        if v is None:
            print(f"[ERR] video {vid} not in DB")
            return 3
        old_status = v.status
        old_path = v.video_path
        v.status = VideoStatus.GENERATING
        v.video_path = None
        s.flush()
        # Avoid duplicate pending tasks for the same video.
        existing = (s.query(Task)
                    .filter(Task.task_type == "generate",
                            Task.video_id == vid,
                            Task.status == "pending")
                    .first())
        if existing:
            print(f"  task:     already pending (id={existing.id}) — leaving as-is")
        else:
            t = Task(
                task_type="generate",
                video_id=vid,
                status="pending",
                run_after=utcnow_naive(),
            )
            s.add(t)
            s.flush()
            print(f"  task:     enqueued (id={t.id}, run_after=now)")

        s.commit()
        print(f"  db:       status {old_status} -> GENERATING; "
              f"video_path {old_path!r} -> None")

    print()
    print("Done. The pipeline daemon will pick this up on its next poll")
    print("(typically within a few seconds). It will:")
    print("  * reuse the existing TTS audio (no EL/Gemini cost)")
    print("  * run Whisper for full word-level alignment")
    print("  * re-fetch backgrounds + recompose with all overlays")
    print()
    print("Watch progress:  Get-Content logs/ai_shorts_factory.log -Wait -Tail 20")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
