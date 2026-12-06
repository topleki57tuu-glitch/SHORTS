from core.db import db
from core.models import Task, Video
import json

with db.get_session() as s:
    print("=== RECENT TASKS ===")
    tasks = s.query(Task).order_by(Task.id.desc()).limit(20).all()
    for t in tasks:
        error_truncated = (t.error_message or "")[:100].replace('\n', ' ')
        try:
            print(f"Task ID: {t.id} | Type: {t.task_type} | Video ID: {t.video_id} | Status: {t.status} | Retries: {t.retry_count} | Error: {error_truncated}".encode('ascii', errors='replace').decode('ascii'))
        except Exception as e:
            print(f"Task ID: {t.id} error printing: {e}")

    print("\n=== STUCK/RUNNING/FAILED TASKS ===")
    stuck_tasks = s.query(Task).filter(Task.status.in_(["running", "failed"])).all()
    for t in stuck_tasks:
        error_truncated = (t.error_message or "")[:100].replace('\n', ' ')
        try:
            print(f"Task ID: {t.id} | Type: {t.task_type} | Video ID: {t.video_id} | Status: {t.status} | Retries: {t.retry_count} | Error: {error_truncated}".encode('ascii', errors='replace').decode('ascii'))
        except Exception as e:
            print(f"Task ID: {t.id} error printing: {e}")

    print("\n=== RECENT VIDEOS ===")
    videos = s.query(Video).order_by(Video.id.desc()).limit(20).all()
    for v in videos:
        try:
            topic_clean = v.topic.encode('ascii', errors='replace').decode('ascii')
            print(f"Video ID: {v.id} | Topic: {topic_clean[:50]} | Status: {v.status.value}".encode('ascii', errors='replace').decode('ascii'))
        except Exception as e:
            print(f"Video ID: {v.id} error printing: {e}")
