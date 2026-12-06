"""
Re-queue a publish task for a completed video that never made it to YouTube.

Usage:
    python scripts/requeue_publish.py 18           # publish ASAP
    python scripts/requeue_publish.py 18 --asap    # alias
"""

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Task, Video


def requeue(video_id: int):
    with db.get_session() as s:
        v = s.get(Video, video_id)
        if not v:
            print(f"Video {video_id} not found.")
            return
        if not getattr(v, "video_path", None):
            print(f"Video {video_id} has no video_path; cannot publish.")
            return

        # Reuse last publish task config if present
        last = (
            s.query(Task)
            .filter(Task.video_id == video_id, Task.task_type == "publish")
            .order_by(Task.id.desc())
            .first()
        )
        config = last.config if last and last.config else json.dumps({"video_id": video_id})

        new = Task(
            task_type="publish",
            video_id=video_id,
            status="pending",
            config=config,
            run_after=None,  # run on next tick
        )
        s.add(new)
        s.commit()
        print(f"Re-queued publish task id={new.id} for video {video_id} (run_after=NOW).")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    requeue(int(sys.argv[1]))
