from core.db import db
from core.models import Task
import datetime

with db.get_session() as session:
    tasks = session.query(Task).order_by(Task.id.desc()).limit(10).all()
    print("Tasks:")
    for t in tasks:
        print(f"Task {t.id}: {t.task_type} | status={t.status} | run_after={t.run_after}")
