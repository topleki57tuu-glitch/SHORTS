from core.db import db
from core.models import Task, Video
import datetime

with db.get_session() as s:
    print("=== RUNNING TASKS ===")
    running_tasks = s.query(Task).filter(Task.status == 'running').all()
    for t in running_tasks:
        print(f"Task ID: {t.id} | Type: {t.task_type} | Video ID: {t.video_id} | Created: {t.created_at} | Status: {t.status}")
        
    print("\n=== PENDING TASKS ===")
    pending_tasks = s.query(Task).filter(Task.status == 'pending').all()
    for t in pending_tasks:
        print(f"Task ID: {t.id} | Type: {t.task_type} | Video ID: {t.video_id} | Created: {t.created_at} | Status: {t.status}")

    print("\n=== RUNNING/PENDING VIDEOS ===")
    videos = s.query(Video).filter(Video.status.in_(['generating', 'rendering', 'publishing', 'pending'])).all()
    for v in videos:
        print(f"Video ID: {v.id} | Status: {v.status} | Topic: {v.topic}")
