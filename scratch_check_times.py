import sys
import datetime
import time
from core.db import db
from core.models import Video, Task, VideoStatus

sys.stdout.reconfigure(encoding='utf-8')


print("System Local Time:", datetime.datetime.now())
print("System UTC Time  :", datetime.datetime.now(datetime.timezone.utc))

with db.get_session() as s:
    print("\nVideos list:")
    for v in s.query(Video).filter(Video.id >= 140).all():
        print(f"Video ID: {v.id}")
        print(f"  Topic: {v.topic}")
        print(f"  Status: {v.status}")
        print(f"  Created: {v.created_at}")
        print(f"  Published: {v.published_at}")
        print(f"  Video Path: {v.video_path}")
        print("-" * 40)

    print("\nTasks list (pending or recently completed):")
    for t in s.query(Task).filter(Task.id >= 260).all():
        print(f"Task ID: {t.id} | Video ID: {t.video_id} | Type: {t.task_type} | Status: {t.status}")
        print(f"  Run After: {t.run_after}")
        print(f"  Completed: {t.completed_at}")
        print(f"  Error: {t.error_message}")
        print("-" * 40)
