"""
List active (pending/running) tasks. Optionally clean up zombies.

Usage:
    python scripts/tasks_status.py              # list active tasks
    python scripts/tasks_status.py --cleanup    # mark running >30min as failed
"""

import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

_UTC = timezone.utc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Task


def list_active():
    with db.get_session() as s:
        rows = (
            s.query(Task)
            .filter(Task.status.in_(["pending", "running", "in_progress"]))
            .order_by(Task.id)
            .all()
        )
        if not rows:
            print("No active tasks.")
            return
        print(f"{'id':>4}  {'status':<8}  {'type':<10}  {'video':>5}  {'age':>8}  {'run_after':<22}  info")
        now = datetime.now(_UTC).replace(tzinfo=None)
        for t in rows:
            age = now - (t.created_at or now)
            mins = int(age.total_seconds() // 60)
            ra = t.run_after.strftime("%Y-%m-%d %H:%M UTC") if t.run_after else "-"
            label = ((t.error_message or t.config or "") or "").replace("\n", " ")[:60]
            print(
                f"{t.id:>4}  {t.status:<8}  {t.task_type:<10}  "
                f"{(t.video_id or 0):>5}  {mins:>5}min  {ra:<22}  {label}"
            )


def cleanup_zombies(min_age_minutes: int = 30) -> int:
    cutoff = datetime.now(_UTC).replace(tzinfo=None) - timedelta(minutes=min_age_minutes)
    with db.get_session() as s:
        rows = (
            s.query(Task)
            .filter(Task.status.in_(["running", "in_progress"]), Task.created_at < cutoff)
            .all()
        )
        for t in rows:
            t.status = "failed"
            t.error_message = (t.error_message or "") + " | cleanup: stuck >30min"
        s.commit()
        n = len(rows)
        print(f"Cleaned up {n} zombie task(s).")
        return n


if __name__ == "__main__":
    if "--cleanup" in sys.argv:
        cleanup_zombies()
    list_active()
