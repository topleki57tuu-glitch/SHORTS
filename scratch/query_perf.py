"""Quick query of recent video performance."""
from core.db import db
from core.models import Video

with db.get_session() as s:
    vids = (
        s.query(Video.id, Video.topic, Video.views, Video.avg_view_pct)
        .filter(Video.external_id != None)
        .order_by(Video.id.desc())
        .limit(40)
        .all()
    )

print(f"{'ID':>4} | {'Views':>7} | {'Ret%':>6} | Topic")
print("-" * 100)
for v in vids:
    vid_id = v[0]
    topic = (v[1] or "-")[:70]
    views = int(v[2] or 0)
    ret = float(v[3] or 0.0)
    print(f"{vid_id:4d} | {views:7d} | {ret:5.1f}% | {topic}")
