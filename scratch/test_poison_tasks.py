import sys
import os
sys.path.insert(0, os.path.abspath('d:/SHORTS'))

import asyncio
from core.db import db, init_db
from core.models import Task, Video

init_db()
with db.get_session() as session:
    tasks = session.query(Task).filter(Task.id.in_([1, 12, 16, 17])).all()
    for t in tasks:
        print(f"Task {t.id}: type={t.task_type}, status={t.status}, retries={t.retry_count}, error={t.error_message}")
        if t.video_id:
            v = session.query(Video).filter_by(id=t.video_id).first()
            if v:
                print(f"  -> Video {v.id}: status={v.status}, topic={v.topic}")
