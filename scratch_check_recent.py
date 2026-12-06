import sys
from datetime import datetime, timezone
from core.db import db
from core.models import Video, Task, VideoStatus

sys.stdout.reconfigure(encoding='utf-8')

with db.get_session() as s:
    print(f"Current Local Time: {datetime.now()}")
    print(f"Current UTC Time: {datetime.now(timezone.utc)}")
    
    videos = s.query(Video).filter(Video.id >= 130).order_by(Video.id.asc()).all()
    for v in videos:
        pub_str = f"published_at={v.published_at}" if v.published_at else "published_at=None"
        created_str = f"created_at={v.created_at}"
        video_path_str = f"video_path={v.video_path}" if v.video_path else "video_path=None"
        print(f"Video ID: {v.id} | Status: {v.status.value} | {pub_str} | {created_str} | {video_path_str}")
        print(f"  Topic: {v.topic}")
        print("-" * 60)

    print("\n=== RECENT TASKS ===")
    tasks = s.query(Task).order_by(Task.id.desc()).limit(20).all()
    for t in tasks:
        run_after_str = f"run_after={t.run_after}" if t.run_after else "run_after=None"
        completed_str = f"completed_at={t.completed_at}" if t.completed_at else "completed_at=None"
        print(f"Task ID: {t.id} | Video ID: {t.video_id} | Type: {t.task_type} | Status: {t.status} | {run_after_str} | {completed_str}")
        if t.error_message:
            print(f"  Error: {t.error_message}")
        print("-" * 60)
