"""Smoke test: render a 5-second typewriter MP4 to inspect manually.

Usage:
    python scripts/smoke_typewriter.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.code_animation import make_typewriter_mp4


def main() -> None:
    code = (
        "def slow_loop(items):\n"
        "    i = 0\n"
        "    for item in items:\n"
        "        print(i, item)\n"
        "        i += 1"
    )
    out = Path("smoke_typewriter.mp4")
    t0 = time.perf_counter()
    p = make_typewriter_mp4(
        code,
        out_path=out,
        lang="python",
        duration_s=5.0,
    )
    elapsed = time.perf_counter() - t0
    print(f"wrote {p} ({p.stat().st_size // 1024} KB) in {elapsed:.2f}s")
    print("\nOpen smoke_typewriter.mp4 and verify:")
    print(" - 1080x1920 vertical frame")
    print(" - Code reveals line by line")
    print(" - Cursor blinks (~2 Hz)")
    print(" - Last second holds the full snippet")


if __name__ == "__main__":
    main()
