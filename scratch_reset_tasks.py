from core.db import db
from core.models import Task

with db.get_session() as session:
    tasks = session.query(Task).filter(Task.status.in_(["failed", "in_progress", "cancelled"])).all()
    print(f"Found {len(tasks)} tasks to reset.")
    for task in tasks:
        task.status = "pending"
        task.error_message = None
        task.retry_count = 0
    session.commit()
    print("Tasks reset successfully.")
