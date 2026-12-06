"""Dump current DB state for diagnostics."""
from core.db import db as _db
SessionLocal = _db.SessionLocal
from core.models import Task, Video
from sqlalchemy import desc

db = SessionLocal()
print("=== VIDEOS (last 12) ===")
for v in db.query(Video).order_by(desc(Video.id)).limit(12):
    yt = v.external_id or "---"
    topic = (v.topic or "")[:50]
    print(f"  v{v.id:3} status={v.status:12} yt={yt:12} {topic}")

print()
print("=== TASKS (last 15) ===")
for t in db.query(Task).order_by(desc(Task.id)).limit(15):
    err = (t.error_message or "")[:70]
    ttype = getattr(t, 'task_type', getattr(t, 'type', '?'))
    att = getattr(t, 'attempts', getattr(t, 'retry_count', 0))
    print(f"  t{t.id:3} {t.status:13} {ttype:10} v={t.video_id} att={att} {err}")

db.close()
