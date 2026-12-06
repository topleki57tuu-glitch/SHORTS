"""One-shot wrapper: clean artifacts for all PUBLISHED videos past grace.

Usage:
    python scripts/cleanup_published.py            # 24h grace
    python scripts/cleanup_published.py --grace=48 # 48h grace
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.disk_hygiene import post_upload_sweep


def main() -> int:
    grace = 24.0
    for a in sys.argv[1:]:
        if a.startswith("--grace="):
            try:
                grace = float(a.split("=", 1)[1])
            except ValueError:
                pass
    res = post_upload_sweep(grace_hours=grace, apply=True)
    mb = res["freed_bytes"] / (1024 ** 2)
    print(
        f"Cleaned: {res['videos']} published videos, "
        f"{res['files']} files, {mb:.0f} MB freed."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
