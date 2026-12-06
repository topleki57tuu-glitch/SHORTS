"""Quick lookup: which video does a task belong to."""
import sys
from core.db import db as _d
from core.models import Task, Video

session = _d.SessionLocal()
for tid in [int(x) for x in sys.argv[1:]]:
    t = session.query(Task).filter(Task.id == tid).first()
    if not t:
        print(f"task {tid}: not found"); continue
    v = session.query(Video).filter(Video.id == t.video_id).first()
    if not v:
        print(f"task {tid}: video_id={t.video_id} (video not found)"); continue
    yt = v.external_id or "---"
    topic = (v.topic or "")[:80]
    print(f"task {tid}: v{v.id} status={v.status} yt={yt}  topic='{topic}'")
session.close()
