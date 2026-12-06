"""
Reset stuck/failed publish tasks so pipeline can retry them.

- in_progress publish tasks  -> pending (run_after=now)
- failed publish tasks       -> pending (run_after=now), attempts/retry_count=0
"""
import sys
from datetime import datetime, timezone

from core.db import db as _db
from core.models import Task, Video

SessionLocal = _db.SessionLocal
session = SessionLocal()
now = datetime.now(timezone.utc)

reset = 0
for t in session.query(Task).filter(Task.task_type == "publish").all():
    if t.status not in ("in_progress", "failed"):
        continue
    # Only reset if the underlying video is COMPLETED and not yet published.
    v = session.query(Video).filter(Video.id == t.video_id).first()
    if v is None:
        continue
    if v.external_id:  # already published
        continue
    v_status = str(v.status).split(".")[-1].lower()
    if v_status not in ("completed",):
        continue

    print(f"  reset t{t.id} (v{t.video_id}, was {t.status})")
    t.status = "pending"
    t.run_after = now
    t.error_message = None
    if hasattr(t, "attempts"):
        t.attempts = 0
    if hasattr(t, "retry_count"):
        t.retry_count = 0
    reset += 1

session.commit()
session.close()
print(f"\nReset {reset} publish tasks to pending.")
