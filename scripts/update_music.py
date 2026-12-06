"""One-command update for background music.

Usage:
    python scripts/update_music.py          # move incoming tracks + refresh/check
    python scripts/update_music.py --dry-run

Drop new tracks into:
    assets/music_incoming/

This script will:
  1. Move/rename them into assets/music/
  2. Refresh assets/LICENSES.md
  3. Verify licenses
  4. Verify every music file is >= 500 KB so it is not treated as SFX
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.music_update import INCOMING, update_music  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Update background music assets in one command")
    ap.add_argument("--dry-run", action="store_true", help="preview moves without changing files")
    args = ap.parse_args()

    INCOMING.mkdir(parents=True, exist_ok=True)
    result = update_music(apply=not args.dry_run)

    print()
    print("=== Background music update ===")
    print(f"Drop new tracks here: {INCOMING}")
    print(result.summary_text())
    if args.dry_run:
        print()
        print("Dry-run only. Re-run without --dry-run to apply.")
    print()
    if result.command_output and not args.dry_run:
        print("=== Tool output ===")
        for block in result.command_output:
            print(block)
            print()

    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
