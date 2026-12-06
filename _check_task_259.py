from core.db import db
from core.models import Task, Video
import json

with db.get_session() as s:
    t = s.query(Task).filter(Task.id == 259).first()
    if t:
        print(f"Task 259: Type: {t.task_type} | Video ID: {t.video_id} | Status: {t.status} | Retries: {t.retry_count} | Error: {t.error_message}")
        print(f"Config: {t.config}")
    else:
        print("Task 259 not found in database!")

    # Also list the latest 5 tasks
    print("\n--- LATEST 5 TASKS ---")
    latest = s.query(Task).order_by(Task.id.desc()).limit(5).all()
    for task in latest:
        print(f"Task {task.id}: Type={task.task_type} Status={task.status} Video={task.video_id} Error={task.error_message}")
