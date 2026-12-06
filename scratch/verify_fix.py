"""Verify the fix: pipeline query should now find deferred publish tasks."""
import sys, os
sys.path.insert(0, os.getcwd())

from datetime import datetime, timezone
from sqlalchemy import or_
from core.db import db, init_db
from core.models import Task
from core.pipeline import utcnow  # use the patched version

init_db()

now = utcnow()
print(f"utcnow() = {now!r}")
print(f"  tzinfo: {now.tzinfo}")

with db.get_session() as session:
    all_pending = session.query(Task).filter(Task.status == "pending").all()
    for t in all_pending:
        if t.run_after is not None:
            try:
                result = t.run_after <= now
                print(f"  Task {t.id}: run_after={t.run_after} <= utcnow()={now} => {result}")
            except TypeError as e:
                print(f"  Task {t.id}: STILL BROKEN: {e}")
    
    print("\n--- Pipeline query ---")
    pending = (
        session.query(Task)
        .filter(Task.status == "pending")
        .filter(or_(Task.run_after.is_(None), Task.run_after <= now))
        .order_by(Task.run_after.is_(None).desc(), Task.created_at.asc())
        .limit(5)
        .all()
    )
    print(f"Pipeline query returned: {len(pending)} tasks")
    for t in pending:
        print(f"  Task {t.id}: {t.task_type} run_after={t.run_after}")
    
    # Show which tasks will become ready and when
    print("\n--- Schedule ---")
    for t in all_pending:
        if t.run_after:
            delta = (t.run_after - now).total_seconds()
            if delta > 0:
                print(f"  Task {t.id} ({t.task_type} vid={t.video_id}): ready in {delta/60:.0f}min ({t.run_after})")
            else:
                print(f"  Task {t.id} ({t.task_type} vid={t.video_id}): READY NOW (overdue by {-delta/60:.0f}min)")
