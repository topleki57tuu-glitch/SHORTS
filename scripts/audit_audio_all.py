"""Audit all rendered videos for music presence — bulk check.

Runs the new ``audio_validate.validate_render`` over every MP4 in
``output/videos/`` and prints a summary so we can see which past videos
were affected by the same bug as #96.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.audio_validate import validate_render


def main() -> int:
    vdir = Path("output/videos")
    files = sorted(vdir.glob("video_*.mp4"))
    print(f"Found {len(files)} rendered videos\n")

    bad = []
    for f in files:
        ok, info = validate_render(f, music_required=True)
        marker = "OK " if ok else "BAD"
        print(f"  {marker} {f.name:25s}  silent_ratio={info.get('silent_ratio', '-'):>5}  "
              f"min_rms={info.get('min_rms', '-'):>7}  reason={info.get('reason', 'ok')}")
        if not ok:
            bad.append((f.name, info))

    print(f"\n{'='*60}")
    print(f"Summary: {len(bad)} / {len(files)} videos failed audio validation")
    if bad:
        print("\nFailed videos (no music or silent):")
        for name, info in bad:
            print(f"  - {name}: {info.get('reason')} (silent_ratio={info.get('silent_ratio')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
