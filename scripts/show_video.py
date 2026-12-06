"""Print everything we know about a video: DB row, render_report, files, sidecar.

Replaces the ad-hoc probe_video_NN.py scripts that we kept making one-per-video.
Usage:
    python scripts/show_video.py 103
    python scripts/show_video.py 103 --json     # raw render_report as JSON
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "ai_shorts_factory.db"
AUDIO = ROOT / "output" / "audio"
VIDEOS = ROOT / "output" / "videos"
PEXELS = ROOT / "output" / "pexels"


def _fmt_secs(s: float | None) -> str:
    if s is None:
        return "?"
    if s < 1:
        return f"{s*1000:.0f}ms"
    if s < 60:
        return f"{s:.1f}s"
    m = int(s // 60); ss = int(s % 60)
    return f"{m}m{ss:02d}s"


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f} TB"


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: show_video.py <video_id> [--json]")
        return 2
    try:
        vid = int(sys.argv[1])
    except ValueError:
        print(f"video id must be int, got {sys.argv[1]!r}"); return 2
    raw_json = "--json" in sys.argv[2:]

    con = sqlite3.connect(str(DB))
    row = con.execute(
        "SELECT id, topic, status, format_type, hook_style, "
        "created_at, published_at, audio_path, video_path, "
        "external_id, script, render_report "
        "FROM videos WHERE id = ?", (vid,),
    ).fetchone()
    con.close()
    if not row:
        print(f"video {vid} not in DB"); return 1

    (id_, topic, status, fmt, hook, created, published, ap, vp,
     ext, script, rep) = row
    yturl = f"https://youtube.com/watch?v={ext}" if ext else None

    if raw_json:
        print(json.dumps(json.loads(rep) if rep else {}, ensure_ascii=False, indent=2))
        return 0

    print(f"\n=== Video {id_}  ({status}) ===")
    print(f"Topic:        {topic}")
    print(f"Format:       {fmt}    Hook:  {hook}")
    print(f"Created:      {created}")
    print(f"Published:    {published or '—'}")
    print(f"YouTube URL:  {yturl or '—'}")
    print(f"External ID:  {ext or '—'}")

    if script:
        print(f"\n--- Script ({len(script)} chars) ---")
        print(script[:600] + ("..." if len(script) > 600 else ""))

    # Render report.
    if rep:
        try:
            d = json.loads(rep)
        except Exception as e:
            print(f"\nrender_report: parse failed ({e})")
            d = {}
        if d:
            print(f"\n--- Render report ({len(d)} fields) ---")
            # Group: timings first (visual scanability), then flags, then misc.
            timing_keys = sorted(k for k in d if k.endswith("_secs"))
            flag_keys = sorted(k for k in d if isinstance(d[k], bool) and k not in timing_keys)
            other_keys = sorted(k for k in d if k not in timing_keys and k not in flag_keys)
            if timing_keys:
                print("  Timings:")
                total = 0.0
                for k in timing_keys:
                    v = float(d[k])
                    total += v
                    print(f"    {k:<32} {_fmt_secs(v):>8}")
                print(f"    {'(sum of recorded stages)':<32} {_fmt_secs(total):>8}")
            if flag_keys:
                print("  Flags:")
                for k in flag_keys:
                    mark = "✓" if d[k] else "✗"
                    print(f"    [{mark}] {k}")
            if other_keys:
                print("  Other:")
                for k in other_keys:
                    val = d[k]
                    if isinstance(val, (list, dict)):
                        val = json.dumps(val, ensure_ascii=False)[:140]
                    print(f"    {k:<28} {str(val)[:80]}")

    # Files on disk.
    print(f"\n--- Files on disk ---")
    paths = [
        AUDIO / f"video_{vid}.wav",
        AUDIO / f"video_{vid}.words.json",
        AUDIO / f"video_{vid}_music.wav",
        VIDEOS / f"video_{vid}.mp4",
        VIDEOS / f"_bg_prebake_{vid}.mp4",
    ]
    for p in paths:
        if p.exists():
            print(f"  {_fmt_bytes(p.stat().st_size):>10}  {p.relative_to(ROOT)}")
        else:
            print(f"  {'—':>10}  {p.relative_to(ROOT)}")
    # Pexels scene clips.
    pex = sorted(PEXELS.glob(f"pexels_{vid}_*.mp4"))
    if pex:
        print(f"  + {len(pex)} pexels scene clips:")
        for p in pex:
            print(f"      {_fmt_bytes(p.stat().st_size):>10}  {p.name}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
