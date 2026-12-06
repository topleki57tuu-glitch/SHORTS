import sys
from datetime import datetime, timezone, timedelta
from core.db import db
from core.models import Video, Task, VideoStatus
import json

# Force stdout to use UTF-8
sys.stdout.reconfigure(encoding='utf-8')

with db.get_session() as s:
    print(f"Current server time (local): {datetime.now()}")
    print(f"Current UTC time: {datetime.now(timezone.utc)}")
    
    print("\n--- VIDEOS NEAR TODAY/TOMORROW ---")
    videos = s.query(Video).order_by(Video.id.desc()).limit(30).all()
    for v in videos:
        pub_str = f"published_at={v.published_at}" if v.published_at else "published_at=None"
        created_str = f"created_at={v.created_at}"
        topic_clean = v.topic.encode('utf-8', errors='replace').decode('utf-8')
        print(f"Video ID: {v.id} | Topic: {topic_clean[:50]} | Status: {v.status.value} | {pub_str} | {created_str} | ExternalID: {v.external_id}")

    print("\n--- PUBLISH TASKS ---")
    publish_tasks = s.query(Task).filter(Task.task_type == "publish").order_by(Task.id.desc()).limit(20).all()
    for t in publish_tasks:
        run_after_str = f"run_after={t.run_after}" if t.run_after else "run_after=None"
        completed_str = f"completed_at={t.completed_at}" if t.completed_at else "completed_at=None"
        print(f"Task ID: {t.id} | Video ID: {t.video_id} | Status: {t.status} | {run_after_str} | {completed_str} | Retries: {t.retry_count} | Error: {str(t.error_message)[:60]}")
