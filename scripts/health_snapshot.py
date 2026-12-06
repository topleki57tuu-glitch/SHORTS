"""Quick health snapshot of the running pipeline."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Video, VideoStatus


def main() -> int:
    s = db.SessionLocal()
    try:
        cutoff_24h = datetime.now(timezone.utc) - timedelta(hours=24)
        cutoff_7d = datetime.now(timezone.utc) - timedelta(days=7)

        total = s.query(Video).count()
        pub_24h = s.query(Video).filter(Video.published_at >= cutoff_24h).count()
        pub_7d = s.query(Video).filter(Video.published_at >= cutoff_7d).count()
        failed_24h = s.query(Video).filter(
            Video.status == VideoStatus.FAILED, Video.updated_at >= cutoff_24h
        ).count()
        generating = s.query(Video).filter(Video.status == VideoStatus.GENERATING).count()
        latest = (
            s.query(Video.id, Video.topic, Video.status, Video.published_at)
            .order_by(Video.id.desc()).limit(5).all()
        )

        print("=== Pipeline health snapshot ===")
        print(f"Total videos in DB:   {total}")
        print(f"Published last 24h:   {pub_24h}")
        print(f"Published last 7d:    {pub_7d}")
        print(f"Failed in last 24h:   {failed_24h}")
        print(f"Currently GENERATING: {generating}")
        print("\nLast 5 videos:")
        for vid, topic, status, pub in latest:
            t = (topic or "")[:50]
            print(f"  #{vid:>4}  {str(status):20s}  pub={pub}  topic={t!r}")
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
