"""Flip every PUBLISHED video in the local DB to a chosen privacy
status on YouTube (default: public).

Usage:
    python scripts/set_channel_public.py            # dry-run
    python scripts/set_channel_public.py --apply    # actually change privacy
    python scripts/set_channel_public.py --apply --privacy=unlisted

The DB row's privacy status isn't tracked separately — we just walk
`Video.external_id` for every PUBLISHED row and call the YT Data API.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import desc

from core.db import db
from core.models import Video, VideoStatus
from core.youtube_publisher import YouTubePublisher


def main() -> int:
    apply = "--apply" in sys.argv
    privacy = "public"
    for a in sys.argv:
        if a.startswith("--privacy="):
            privacy = a.split("=", 1)[1].strip().lower()
    if privacy not in ("public", "unlisted", "private"):
        print(f"ERR: invalid privacy '{privacy}'. Use public|unlisted|private")
        return 2

    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.external_id, Video.topic)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.external_id.isnot(None))
            .order_by(desc(Video.id))
            .all()
        )

    if not rows:
        print("No published videos with external_id found. Nothing to do.")
        return 0

    print(f"Found {len(rows)} published videos. Target privacy: {privacy}")
    if not apply:
        for vid_id, ext, topic in rows[:10]:
            print(f"  DB#{vid_id}  YT:{ext}  '{(topic or '')[:60]}'")
        if len(rows) > 10:
            print(f"  ... and {len(rows) - 10} more")
        print("\n(dry-run; re-run with --apply to actually change privacy)")
        return 0

    pub = YouTubePublisher()
    ok = err = 0
    for i, (vid_id, ext, topic) in enumerate(rows, 1):
        success = pub.update_privacy(ext, privacy=privacy)
        if success:
            ok += 1
            print(f"[{i}/{len(rows)}] OK   DB#{vid_id} YT:{ext} -> {privacy}")
        else:
            err += 1
            print(f"[{i}/{len(rows)}] FAIL DB#{vid_id} YT:{ext}")
        # YT Data API: videos.update = 50 units. 10k/day budget -> we can
        # do ~200/day comfortably; throttle to be polite.
        time.sleep(0.3)

    print(f"\nDone: {ok} updated, {err} failed.")
    return 0 if err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
