"""Find duplicate publishes — videos uploaded twice to YouTube."""
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from core.db import db
from core.models import Video

# Force UTF-8 stdout so Cyrillic topics don't crash on Windows cp1251.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main():
    with db.get_session() as ses:
        cutoff = datetime.now(timezone.utc) - timedelta(days=3)
        # Drop tz info because some rows store naive timestamps.
        cutoff_naive = cutoff.replace(tzinfo=None)

        videos = (
            ses.query(Video)
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at >= cutoff_naive)
            .order_by(Video.published_at.desc())
            .all()
        )

        # Materialise INSIDE session.
        rows = [
            {
                "id": v.id,
                "ext_id": v.external_id,
                "topic": (v.topic or "")[:80],
                "published_at": v.published_at,
                "views": v.views or 0,
            }
            for v in videos
        ]

    print(f"=== Last {len(rows)} publishes (3 days) ===\n")
    for r in rows:
        print(f"  id={r['id']:4d}  ext={r['ext_id']:>15s}  "
              f"published={r['published_at']}  views={r['views']:>5d}  "
              f"topic={r['topic']!r}")

    # Group by topic prefix (first 50 chars) to find duplicates.
    by_topic: dict[str, list] = defaultdict(list)
    for r in rows:
        by_topic[r["topic"][:50]].append(r)

    print("\n=== Duplicate-topic groups (>=2 publishes, last 3 days) ===\n")
    any_dups = False
    for topic, group in by_topic.items():
        if len(group) >= 2:
            any_dups = True
            print(f"Topic: {topic!r}")
            for r in sorted(group, key=lambda x: x["published_at"]):
                print(f"  video_id={r['id']:4d}  ext={r['ext_id']:>15s}  "
                      f"published={r['published_at']}  views={r['views']:>5d}")
            print()
    if not any_dups:
        print("No duplicates by topic prefix.")


if __name__ == "__main__":
    main()
