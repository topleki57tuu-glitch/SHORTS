"""Smoke-render a single video with ALL new visual overlays enabled.

Reuses the script + audio + word timings from an existing completed video
(default: 117) so we don't burn TTS / Pexels quotas. Output goes to a
distinct path so the production MP4 isn't overwritten.

Usage (from project root):

    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONPATH = (Get-Location).Path
    C:\Python314\python.exe scripts/smoke_render_overlays.py            # video 117
    C:\Python314\python.exe scripts/smoke_render_overlays.py --video 118
    C:\Python314\python.exe scripts/smoke_render_overlays.py --no-quiz  # skip ZA

What it forces ON:
  ZA  QUIZ_CARDS_ENABLED               -- interactive question card
  ZB  AUDIO_WAVEFORM_ENABLED           -- neon equalizer above subs
  ZC  NEON_GLOW_ENABLED                -- breathing border glow
  ZD  SPLIT_SCREEN_SATISFYING_ENABLED  -- subway-surfers bottom strip

After the render finishes, the script prints the absolute output path so
you can open it directly in any video player.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _load_word_timings(words_json: Path) -> list[dict]:
    if not words_json.exists():
        return []
    try:
        data = json.loads(words_json.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"WARN: could not parse {words_json.name}: {e}")
        return []
    # Sidecars from elevenlabs/whisper share the same shape: a list of
    # {word, start, end} dicts at the top level OR nested under "words".
    if isinstance(data, dict):
        data = data.get("words") or data.get("timings") or []
    return data or []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=int, default=117,
                        help="ID of existing video to reuse assets from")
    parser.add_argument("--no-quiz", action="store_true")
    parser.add_argument("--no-waveform", action="store_true")
    parser.add_argument("--no-glow", action="store_true")
    parser.add_argument("--no-split", action="store_true")
    args = parser.parse_args()

    # Toggle settings BEFORE importing video_composer — the composer reads
    # via getattr(settings, ...) at call time, but we set env vars too in
    # case any flag is consumed via os.environ elsewhere.
    flags = {
        "QUIZ_CARDS_ENABLED": not args.no_quiz,
        "AUDIO_WAVEFORM_ENABLED": not args.no_waveform,
        "NEON_GLOW_ENABLED": not args.no_glow,
        "SPLIT_SCREEN_SATISFYING_ENABLED": not args.no_split,
    }
    for k, v in flags.items():
        os.environ[k] = "1" if v else "0"

    from config import settings
    for k, v in flags.items():
        setattr(settings, k, v)

    from core.db import db
    from core.models import Video
    from core.video_composer import video_composer

    with db.get_session() as s:
        v = s.get(Video, args.video)
        if v is None:
            print(f"ERROR: video {args.video} not found in DB")
            return 1
        script = v.script or ""
        topic = v.topic or ""

    audio_path = ROOT / "output" / "audio" / f"video_{args.video}.wav"
    words_path = ROOT / "output" / "audio" / f"video_{args.video}.words.json"

    if not audio_path.exists():
        print(f"ERROR: missing audio asset {audio_path}")
        return 1

    words = _load_word_timings(words_path)

    # Pick whichever existing backgrounds we can find for this video.
    # Composer is happy with either a list of paths or a single path; if
    # nothing's found it falls back to a solid colour. For a smoke render
    # that's acceptable.
    bg_dir = ROOT / "output" / "broll"
    backgrounds = sorted(bg_dir.glob(f"video_{args.video}_scene_*.mp4"))
    if not backgrounds:
        # Maybe brolls live elsewhere; widen the search.
        backgrounds = sorted(
            (ROOT / "output").rglob(f"*video_{args.video}_scene_*.mp4")
        )

    print("=" * 70)
    print(f"Smoke-render: video {args.video}")
    print(f"  topic       : {topic[:80]}")
    print(f"  script chars: {len(script)}")
    print(f"  audio       : {audio_path.name}")
    print(f"  words       : {len(words)}")
    print(f"  brolls      : {len(backgrounds)}")
    print("Overlay flags:")
    for k, val in flags.items():
        print(f"  {k:<40s} = {val}")
    print("=" * 70)

    # Re-route the output so we don't overwrite the production MP4.
    smoke_dir = ROOT / "output" / "videos" / "_smoke"
    smoke_dir.mkdir(parents=True, exist_ok=True)
    # The composer hard-codes ``self.output_dir / f"video_{id}.mp4"`` so to
    # avoid a clash we point output_dir to the smoke folder for this run.
    original_output_dir = video_composer.output_dir
    video_composer.output_dir = smoke_dir

    t0 = time.time()
    try:
        out = video_composer.compose(
            audio_path=str(audio_path),
            script=script,
            video_id=args.video,
            backgrounds=[str(p) for p in backgrounds] or None,
            words=words,
        )
    finally:
        video_composer.output_dir = original_output_dir

    elapsed = time.time() - t0
    out_path = Path(out)
    size_mb = out_path.stat().st_size / (1024 * 1024) if out_path.exists() else 0
    print()
    print(f"OK  rendered in {elapsed:.1f}s -> {out_path}  ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
