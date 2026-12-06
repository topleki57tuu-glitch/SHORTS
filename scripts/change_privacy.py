"""
Flip privacy of already-uploaded videos on YouTube.

Usage:
    python scripts/change_privacy.py unlisted
    python scripts/change_privacy.py public
    python scripts/change_privacy.py public --only-published
    python scripts/change_privacy.py public --ids XLQ...,QCt...

Reads every Video row that has an `external_id` and calls videos.update().
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


from core.db import db
from core.models import Video


VALID = {"public", "unlisted", "private"}


def _resolve_ids(only_published: bool, explicit: list[str]) -> list[str]:
    if explicit:
        return [x.strip() for x in explicit if x.strip()]
    s = db.SessionLocal()
    try:
        q = s.query(Video).filter(Video.external_id.isnot(None))
        if only_published:
            from core.models import VideoStatus
            q = q.filter(Video.status == VideoStatus.PUBLISHED)
        ids = [v.external_id for v in q.all()]
    finally:
        s.close()
    return ids


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in VALID:
        print(f"Usage: python scripts/change_privacy.py <{' | '.join(VALID)}> "
              f"[--only-published] [--ids a,b,c]")
        sys.exit(1)

    status = sys.argv[1]
    only_published = "--only-published" in sys.argv
    explicit_ids: list[str] = []
    for i, a in enumerate(sys.argv):
        if a == "--ids" and i + 1 < len(sys.argv):
            explicit_ids = sys.argv[i + 1].split(",")

    ids = _resolve_ids(only_published, explicit_ids)
    if not ids:
        print("No YouTube video IDs found.")
        return

    from core.youtube_publisher import youtube_publisher
    svc = youtube_publisher._get_service()

    print(f"Flipping {len(ids)} video(s) to '{status}':")
    ok = fail = 0
    for vid in ids:
        try:
            # Need existing snippet to update — fetch minimal info.
            resp = svc.videos().list(part="snippet,status", id=vid).execute()
            items = resp.get("items", [])
            if not items:
                print(f"  {vid}  NOT FOUND")
                fail += 1
                continue
            item = items[0]
            body = {
                "id": vid,
                "status": {
                    "privacyStatus": status,
                    "selfDeclaredMadeForKids": item["status"].get("selfDeclaredMadeForKids", False),
                },
                "snippet": item["snippet"],  # required by API when part=snippet
            }
            svc.videos().update(part="status,snippet", body=body).execute()
            print(f"  {vid}  OK")
            ok += 1
        except Exception as e:
            print(f"  {vid}  FAIL: {e}")
            fail += 1

    print(f"\nDone: {ok} updated, {fail} failed.")


if __name__ == "__main__":
    main()
