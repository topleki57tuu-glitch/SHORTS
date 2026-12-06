"""
Post-download music normalizer.

Workflow:
  1. User drops Pixabay (or any royalty-free) mp3s into assets/music_incoming/.
  2. This script moves them to assets/music/, standardizes names, and
     regenerates assets/LICENSES.md entries using each file's ID3 title/
     artist tags as Pixabay download names embed those.

If mutagen is not installed the renamer still works (uses just the
filename) — you lose the "pretty name" step but the license is still
recorded.

Run:
    python scripts/finalize_music.py           # dry-run
    python scripts/finalize_music.py --apply
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INCOMING = ROOT / "assets" / "music_incoming"
ACTIVE = ROOT / "assets" / "music"
LICENSES = ROOT / "assets" / "LICENSES.md"


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\s-]", "", s).strip().lower()
    s = re.sub(r"[\s_-]+", "_", s)
    return s[:60] or "track"


def _read_tags(p: Path) -> dict:
    try:
        from mutagen import File as MFile  # type: ignore
        mf = MFile(str(p))
        if not mf:
            return {}
        tags = {}
        for key in ("title", "artist", "TIT2", "TPE1"):
            if key in mf:
                v = mf[key]
                if hasattr(v, "text"):
                    v = v.text
                if isinstance(v, list):
                    v = v[0] if v else ""
                tags[key.lower()] = str(v)
        return tags
    except Exception:
        return {}


def main() -> int:
    apply = "--apply" in sys.argv
    if not INCOMING.exists():
        INCOMING.mkdir(parents=True)
        print(f"Created {INCOMING}. Drop your Pixabay .mp3s here and re-run.")
        return 0

    incoming_files = sorted(
        [p for p in INCOMING.iterdir() if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
    )
    rebuild_only = "--rebuild-licenses" in sys.argv
    if not incoming_files and not rebuild_only:
        print(f"No audio files in {INCOMING}. Nothing to do.")
        print("(use --rebuild-licenses to just regenerate LICENSES.md from current assets/music/)")
        return 0
    if rebuild_only:
        # Skip the move step; jump straight to LICENSES regen below.
        moves = []
        apply = True
        incoming_files = []

    print(f"=== Processing {len(incoming_files)} file(s) ===\n")
    moves: list[tuple[Path, Path, str, str]] = []  # (src, dst, title, artist)
    for src in incoming_files:
        tags = _read_tags(src)
        title = tags.get("title") or tags.get("tit2") or src.stem
        artist = tags.get("artist") or tags.get("tpe1") or "Pixabay"
        # Strip Pixabay's boilerplate suffixes.
        title = re.sub(r"\s*-?\s*\d{5,}\s*$", "", title).strip()
        stem = _slug(title) or _slug(src.stem)
        dst = ACTIVE / f"{stem}.mp3"
        n = 2
        while dst.exists() and dst.name != src.name:
            dst = ACTIVE / f"{stem}_{n}.mp3"
            n += 1
        moves.append((src, dst, title, artist))
        print(f"  {src.name}\n    -> {dst.name}\n    title={title!r}  artist={artist!r}")

    if not apply:
        print("\n(dry-run; re-run with --apply)")
        return 0

    ACTIVE.mkdir(parents=True, exist_ok=True)
    for src, dst, _t, _a in moves:
        shutil.move(str(src), str(dst))
    print(f"\nMoved {len(moves)} file(s) to {ACTIVE}.")

    # Regenerate the Music section of LICENSES.md.
    all_music = sorted(ACTIVE.glob("*.mp3")) + sorted(ACTIVE.glob("*.wav"))
    lines = []
    for p in all_music:
        lines.append(
            f"| {p.name} | https://pixabay.com/music/search/?q={_slug(p.stem)} | Pixabay Content License |"
        )
    if LICENSES.exists():
        text = LICENSES.read_text(encoding="utf-8")
        # Replace the Music table body.
        pattern = re.compile(
            r"(## Music \(`assets/music/`\)\s*\n\n\| File \| Source URL \| License \|\n\|[^\n]*\|\n)(.*?)(\n\n##)",
            re.DOTALL,
        )
        new_block = "\n".join(lines) + "\n"
        if pattern.search(text):
            text = pattern.sub(lambda m: m.group(1) + new_block + m.group(3), text)
            LICENSES.write_text(text, encoding="utf-8")
            print(f"Updated {LICENSES} with {len(lines)} music rows.")
        else:
            print(f"WARN: couldn't locate Music section in {LICENSES}; write manually")
    return 0


if __name__ == "__main__":
    sys.exit(main())
