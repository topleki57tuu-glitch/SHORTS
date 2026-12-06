"""
Pre-public license sanity check.

Reads `assets/LICENSES.md` and verifies:
  1. Every file currently in assets/music/ and assets/sfx/ has a row.
  2. No row is left with `<FILL IN>`.
Exits non-zero on either failure — can be wired into CI or watchdog.

Usage:
    python scripts/verify_licenses.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LICENSE_MD = ROOT / "assets" / "LICENSES.md"
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg"}


def main() -> int:
    if not LICENSE_MD.exists():
        print(f"FAIL: {LICENSE_MD} missing")
        return 2
    text = LICENSE_MD.read_text(encoding="utf-8")

    # Which files we ship.
    files = set()
    for sub in ("music", "sfx"):
        d = ROOT / "assets" / sub
        if not d.exists():
            continue
        for p in d.iterdir():
            if p.suffix.lower() in AUDIO_EXTS:
                files.add(p.name)

    missing_rows = [f for f in sorted(files) if f not in text]
    unfilled = text.count("<FILL IN>")

    if missing_rows:
        print("FAIL: files without a license row:")
        for f in missing_rows:
            print(f"  - {f}")
    if unfilled:
        print(f"FAIL: {unfilled} unfilled <FILL IN> placeholders in LICENSES.md")

    if not missing_rows and not unfilled:
        print(f"OK: {len(files)} audio files all have licenses on record.")
        return 0
    print("\nBefore switching channel to public, resolve the issues above.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
