from core.db import db
from core.models import Video, VideoStatus
with db.get_session() as s:
    rows = (s.query(Video)
              .filter(Video.status == VideoStatus.PUBLISHED)
              .order_by(Video.published_at.desc()).limit(8).all())
    for v in rows:
        topic = (v.topic or "")[:50]
        print(f"{v.id}: {v.published_at} | ext={v.external_id} | {topic}")
