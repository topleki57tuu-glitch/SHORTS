"""
Inspect per-video render reports stored in ``videos.render_report``.

Usage::

    # Single video — full report
    python scripts/render_reports.py 96

    # Last N videos — one-line summary table
    python scripts/render_reports.py --recent 20

    # Anomaly hunt — only videos with at least one missing/failed subsystem
    python scripts/render_reports.py --bad

This is the dashboard you reach for when someone asks "why does video N
have no music" — answers in 1 SQL query instead of 4MB of grep.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import db
from core.models import Video


def _load(video_id: int) -> tuple[dict, dict] | None:
    with db.get_session() as s:
        row = (
            s.query(
                Video.id, Video.topic, Video.status,
                Video.video_path, Video.published_at, Video.render_report,
            )
            .filter(Video.id == video_id)
            .first()
        )
    if not row:
        return None
    meta = {
        "id": row[0], "topic": row[1], "status": str(row[2]),
        "video_path": row[3], "published_at": row[4],
    }
    try:
        report = json.loads(row[5]) if row[5] else {}
    except Exception:
        report = {"_parse_error": True, "_raw": row[5][:200] if row[5] else ""}
    return meta, report


def _is_bad(report: dict) -> bool:
    """A render is 'bad' if any signal in the report indicates a regression."""
    if report.get("audio_validate_ok") is False:
        return True
    if report.get("music_pool_size", 0) > 0 and report.get("music_mix_mode") == "none":
        return True
    if report.get("music_ducking_attempted") and not report.get("music_ducking_ok"):
        # Flat fallback works, but worth surfacing — quality is degraded.
        return True
    if report.get("music_mix_error") or report.get("music_ducking_error"):
        return True
    return False


def _short_summary(meta: dict, report: dict) -> str:
    music = report.get("music_track") or "-"
    mix = report.get("music_mix_mode", "?")
    duck = "ok" if report.get("music_ducking_ok") else (
        "fail" if report.get("music_ducking_attempted") else "off"
    )
    av = report.get("audio_validate", {}) or {}
    av_ok = report.get("audio_validate_ok")
    av_marker = "?" if av_ok is None else ("OK" if av_ok else "BAD")
    silent = av.get("silent_ratio", "-")
    sfx_n = report.get("sfx_numeric_count", 0)
    sfx_c = report.get("sfx_cut_count", 0)
    bad = "[!] " if _is_bad(report) else "    "
    return (
        f"{bad}#{meta['id']:>4}  music={music[:24]:24s}  "
        f"mix={mix:6s} duck={duck:4s}  "
        f"av={av_marker} silent={silent}  "
        f"sfx={sfx_n}+{sfx_c}"
    )


def cmd_single(video_id: int) -> int:
    loaded = _load(video_id)
    if not loaded:
        print(f"Video {video_id} not found.")
        return 1
    meta, report = loaded
    print(f"=== Video {meta['id']}: {meta['topic'] or '<no topic>'}")
    print(f"  status={meta['status']}  published={meta['published_at']}")
    print(f"  video_path={meta['video_path']}")
    if not report:
        print("\n(no render report — video predates this feature)")
        return 0
    print("\n--- render_report ---")
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    print()
    if _is_bad(report):
        print("[!] This video has regressions; see above.")
    else:
        print("[OK] No regressions detected.")
    return 0


def cmd_recent(n: int, only_bad: bool = False) -> int:
    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.topic, Video.status, Video.render_report)
            .order_by(Video.id.desc())
            .limit(n if not only_bad else max(n, 200))  # scan wider when filtering
            .all()
        )
    printed = 0
    for vid, topic, status, raw in rows:
        try:
            report = json.loads(raw) if raw else {}
        except Exception:
            report = {}
        if only_bad and not _is_bad(report):
            continue
        meta = {"id": vid, "topic": topic, "status": str(status)}
        print(_short_summary(meta, report))
        printed += 1
        if printed >= n:
            break
    if printed == 0:
        print("(no matching videos)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect per-video render reports")
    ap.add_argument("video_id", nargs="?", type=int, help="Show full report for this video")
    ap.add_argument("--recent", type=int, default=None, help="Show last N as one-line summaries")
    ap.add_argument("--bad", action="store_true", help="Only show videos with regressions")
    args = ap.parse_args()

    if args.video_id is not None:
        return cmd_single(args.video_id)
    n = args.recent or (50 if args.bad else 20)
    return cmd_recent(n, only_bad=args.bad)


if __name__ == "__main__":
    raise SystemExit(main())
