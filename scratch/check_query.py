"""Reproduce the exact SQLAlchemy query the pipeline uses."""
import sys, os
sys.path.insert(0, os.getcwd())

from datetime import datetime, timezone
from sqlalchemy import or_
from core.db import db, init_db
from core.models import Task

init_db()

now_utc = datetime.now(timezone.utc)
print(f"utcnow() = {now_utc!r}")
print(f"  type: {type(now_utc)}")
print(f"  tzinfo: {now_utc.tzinfo}")

with db.get_session() as session:
    # First check what SQLAlchemy thinks
    all_pending = session.query(Task).filter(Task.status == "pending").all()
    print(f"\nAll pending tasks: {len(all_pending)}")
    for t in all_pending:
        print(f"  Task {t.id}: type={t.task_type}, run_after={t.run_after!r} (type={type(t.run_after).__name__})")
        if t.run_after is not None:
            # Check if comparison works
            try:
                result = t.run_after <= now_utc
                print(f"    run_after <= utcnow() => {result}")
            except TypeError as e:
                print(f"    run_after <= utcnow() => TypeError: {e}")
            # Try naive comparison
            naive_utc = now_utc.replace(tzinfo=None)
            result2 = t.run_after <= naive_utc
            print(f"    run_after <= naive_utc ({naive_utc}) => {result2}")
    
    # Now run the actual pipeline query
    print("\n--- Running pipeline query ---")
    pending = (
        session.query(Task)
        .filter(Task.status == "pending")
        .filter(or_(Task.run_after.is_(None), Task.run_after <= now_utc))
        .order_by(Task.run_after.is_(None).desc(), Task.created_at.asc())
        .limit(5)
        .all()
    )
    print(f"Pipeline query returned: {len(pending)} tasks")
    for t in pending:
        print(f"  Task {t.id}: {t.task_type} run_after={t.run_after}")
