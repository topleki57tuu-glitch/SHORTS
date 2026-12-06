"""Run DB migration + test analytics persist locally."""
from sqlalchemy import text

from core.db import db
from core.models import Video
from core.analytics_persist import refresh_video_analytics


db.create_tables()

print()
print("=== columns in videos table ===")
with db.engine.connect() as c:
    cols = [r[1] for r in c.execute(text("PRAGMA table_info(videos)"))]
    for col in cols:
        print(" -", col)

print()
print("=== running analytics persist (last 14 days) ===")
n = refresh_video_analytics(only_recent_days=14)
print(f"Updated {n} videos")

print()
print("=== last 5 published ===")
with db.get_session() as s:
    rows = (
        s.query(Video.id, Video.topic, Video.views, Video.avg_view_pct, Video.ctr)
        .filter(Video.external_id.isnot(None))
        .order_by(Video.id.desc())
        .limit(5)
        .all()
    )
    for r in rows:
        topic = (r[1] or "")[:50]
        print(f"  #{r[0]}: views={r[2]} ret={r[3]} ctr={r[4]} | {topic}")
