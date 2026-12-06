"""Quick smoke check for YouTube Analytics scope after re-auth."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.youtube_analytics import _has_analytics_scope, fetch_retention
from core.db import db
from core.models import Video

print("analytics scope:", _has_analytics_scope())

with db.get_session() as s:
    eids = [
        v.external_id
        for v in s.query(Video)
        .filter(Video.external_id.isnot(None))
        .order_by(Video.id.desc())
        .limit(3)
        .all()
    ]
print("testing on:", eids)
if eids:
    data = fetch_retention(eids, days=60)
    for k, v in data.items():
        views = v.get("views", 0)
        subs = v.get("subscribers_gained", 0)
        ret = v.get("avg_view_percentage", 0)
        print(f"  {k}: views={views} subs={subs} ret={ret}%")
