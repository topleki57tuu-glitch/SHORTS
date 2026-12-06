"""
Translate top-performing videos into another language.

Usage:
  python scripts/translate_top.py            # default: top 3 -> en
  python scripts/translate_top.py --lang es --limit 5
  python scripts/translate_top.py --video-id 42 --lang en
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Allow `python scripts/translate_top.py` from project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.multilang import SUPPORTED_LANGS, translate_top, translate_video  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lang", default="en", choices=list(SUPPORTED_LANGS.keys()))
    ap.add_argument("--limit", type=int, default=3)
    ap.add_argument("--video-id", type=int, default=None,
                    help="Translate one specific video instead of top-N.")
    args = ap.parse_args()

    async def run() -> None:
        if args.video_id is not None:
            sc = await translate_video(args.video_id, args.lang)
            print("OK" if sc else "FAIL")
            return
        results = await translate_top(args.lang, args.limit)
        print(f"Translated {len(results)} videos to {args.lang}")
        for sc in results:
            print(f"  - video {sc['video_id']}: {sc['translated_title']}")
            print(f"    -> {sc['video_path']}")

    asyncio.run(run())


if __name__ == "__main__":
    main()
