"""
Run the *new* (stricter) quality_gate against every already-published video.
Surfaces hidden landmines that would have been caught had the gate been
this strict at upload time.

Run:
    python scripts/audit_published.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Video
from core.quality_gate import validate


def main():
    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.external_id, Video.video_path, Video.topic, Video.views)
            .filter(Video.external_id.isnot(None))
            .order_by(Video.id.desc())
            .all()
        )

    print(f"=== Re-validating {len(rows)} published videos against strict gate ===\n")
    bad = []
    for vid, ext, vp, topic, views in rows:
        if not vp:
            print(f"  #{vid:3d}  [{ext}]  NO LOCAL FILE   {(topic or '')[:55]}")
            bad.append({"id": vid, "ext": ext, "reason": "no local file",
                        "topic": topic, "views": views})
            continue
        ok, why = validate(vp)
        flag = "OK  " if ok else "FAIL"
        print(f"  #{vid:3d}  [{ext}]  {flag}  views={views or 0:>4d}  {why}")
        if not ok:
            bad.append({"id": vid, "ext": ext, "reason": why, "topic": topic,
                        "views": views})

    if bad:
        print("\n=== HIDDEN LANDMINES (already on YouTube, would be rejected today) ===")
        for b in bad:
            print(f"  https://youtu.be/{b['ext']}  views={b['views'] or 0}  "
                  f"reason={b['reason']}\n     {(b['topic'] or '')[:80]}")
    else:
        print("\nAll published videos still pass the strict gate.")


if __name__ == "__main__":
    main()
