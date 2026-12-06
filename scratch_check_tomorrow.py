import sys
from datetime import datetime, timezone, timedelta
from core.db import db
from core.models import Video, Task, VideoStatus

sys.stdout.reconfigure(encoding='utf-8')

with db.get_session() as s:
    now_local = datetime.now()
    now_utc = datetime.now(timezone.utc)
    print(f"Local time: {now_local}")
    print(f"UTC time: {now_utc}")
    
    # Let's check videos created or scheduled recently
    print("\n=== LATEST VIDEOS ===")
    videos = s.query(Video).order_by(Video.id.desc()).limit(15).all()
    for v in videos:
        print(f"ID: {v.id} | Status: {v.status.value} | Created: {v.created_at} | Published: {v.published_at} | ExtID: {v.external_id}")
        print(f"  Topic: {v.topic}")
        
    print("\n=== LATEST TASKS ===")
    tasks = s.query(Task).order_by(Task.id.desc()).limit(15).all()
    for t in tasks:
        print(f"Task ID: {t.id} | Video ID: {t.video_id} | Type: {t.task_type} | Status: {t.status} | Run After: {t.run_after} | Completed: {t.completed_at}")
        if t.error_message:
            print(f"  Error: {t.error_message}")
