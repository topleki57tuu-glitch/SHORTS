from core.db import db
from core.models import Video, VideoStatus
with db.get_session() as s:
    rows = (s.query(Video)
              .filter(Video.topic.contains("рекоменд"))
              .order_by(Video.id.desc()).limit(5).all())
    for v in rows:
        status = v.status.value if v.status else "?"
        topic = (v.topic or "")[:60]
        print(f"id={v.id} | status={status} | ext={v.external_id} | "
              f"pub={v.published_at} | {topic}")
