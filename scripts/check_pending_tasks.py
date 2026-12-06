"""Quick diagnostic: show pending tasks and their next-attempt times."""
from datetime import datetime, timezone
from core.db import db
from core.models import Task


def main():
    with db.get_session() as ses:
        pending = ses.query(Task).filter(Task.status == "pending").all()
        now = datetime.now(timezone.utc)
        print(f"Now (UTC): {now.isoformat()}")
        print(f"Pending tasks: {len(pending)}\n")
        for t in pending:
            ra = t.run_after
            delta_s = None
            if ra:
                if ra.tzinfo is None:
                    ra = ra.replace(tzinfo=timezone.utc)
                delta_s = (ra - now).total_seconds()
            err = (t.error_message or "")[:120]
            print(f"  id={t.id} type={t.task_type} retries={t.retry_count}")
            print(f"    err: {err}")
            print(f"    run_after={ra}  (in {delta_s}s from now)" if ra
                  else "    run_after=None (eligible immediately)")
            print(f"    created={t.created_at}\n")


if __name__ == "__main__":
    main()
