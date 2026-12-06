"""
Refresh ``assets/LICENSES.md`` from the actual filesystem.

Purpose: whenever you drop new tracks into ``assets/music/`` or
``assets/sfx/``, run this script to regenerate the file/license tables
without losing manually-curated Source URL / License columns.

How it works:
  1. Parse the existing LICENSES.md to capture every row that's already
     filled in (keyed by filename).
  2. Walk ``assets/music/`` and ``assets/sfx/``.
  3. For each file:
       - If we have an existing row, reuse it verbatim.
       - Otherwise emit a default Pixabay-search URL guess + a
         ``Pixabay Content License`` placeholder. (Edit the row by hand
         if the actual source differs — Incompetech / Mixkit / etc.)
  4. Write the new LICENSES.md, preserving the prose, headers, the
     "Footage" section, and the verification checklist.

Usage::

    python scripts/refresh_licenses.py            # rewrite + show diff
    python scripts/refresh_licenses.py --check    # exit non-zero if changes needed
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LICENSE_MD = ROOT / "assets" / "LICENSES.md"
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg"}

# Section header markers in LICENSES.md. We rewrite the table BETWEEN
# each ``## Music`` / ``## SFX`` heading and the next ``##`` heading.
SECTION_MUSIC = "## Music (`assets/music/`)"
SECTION_SFX = "## SFX (`assets/sfx/`)"
TABLE_HEADER = "| File | Source URL | License |\n|------|-----------|---------|"


def _parse_existing_rows(text: str) -> dict[str, str]:
    """Return ``{filename: full_table_row}`` from the current MD."""
    rows: dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("| ") or "|------|" in line:
            continue
        if "| File |" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 3:
            continue
        fname = cells[0]
        if "." not in fname:
            continue
        rows[fname] = line
    return rows


def _stem_for_pixabay(filename: str) -> str:
    """Strip extension and any ``-NNNNN`` numeric tail Pixabay appends."""
    stem = Path(filename).stem
    # ``foo-bar-12345`` → ``foo-bar``
    stem = re.sub(r"-\d+$", "", stem)
    return stem


def _generate_row(filename: str, kind: str) -> str:
    """Default row: best-guess Pixabay search URL + Pixabay license."""
    stem = _stem_for_pixabay(filename)
    base = "music" if kind == "music" else "sound-effects"
    url = f"https://pixabay.com/{base}/search/?q={stem}"
    return f"| {filename} | {url} | Pixabay Content License |"


def _scan_dir(subdir: str) -> list[str]:
    d = ROOT / "assets" / subdir
    if not d.exists():
        return []
    return sorted(
        p.name for p in d.iterdir()
        if p.suffix.lower() in AUDIO_EXTS
    )


def _row_belongs_to_kind(row: str, kind: str) -> bool:
    """A preserved row is valid for ``kind`` only if its URL path matches.

    Without this guard, moving a file from ``assets/music/`` to
    ``assets/sfx/`` would keep the obsolete ``/music/search/?q=…`` URL.
    """
    if kind == "music":
        return "/music/" in row or "incompetech" in row or "mixkit" in row \
            or "audiolibrary" in row or "<FILL IN>" in row
    # kind == "sfx"
    return "/sound-effects/" in row or "<FILL IN>" in row


def _build_table(filenames: list[str], existing: dict[str, str], kind: str) -> str:
    out = [TABLE_HEADER]
    for fn in filenames:
        prev = existing.get(fn)
        if prev and _row_belongs_to_kind(prev, kind):
            out.append(prev)
        else:
            out.append(_generate_row(fn, kind))
    return "\n".join(out)


def _replace_section(text: str, header: str, new_table: str) -> str:
    """Replace the table that follows ``header`` up to the next ``## `` heading."""
    if header not in text:
        # Append a new section at the end if the header is missing.
        return text.rstrip() + f"\n\n{header}\n\n{new_table}\n"
    start = text.index(header) + len(header)
    # Find the next top-level heading after the header.
    rest = text[start:]
    m = re.search(r"\n## ", rest)
    end = start + m.start() if m else len(text)
    return text[:start] + "\n\n" + new_table + "\n\n" + text[end:].lstrip("\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="Exit 1 if LICENSES.md would change (CI/pre-commit mode).")
    args = ap.parse_args()

    if not LICENSE_MD.exists():
        print(f"FAIL: {LICENSE_MD} missing"); return 2
    original = LICENSE_MD.read_text(encoding="utf-8")
    existing = _parse_existing_rows(original)

    music = _scan_dir("music")
    sfx = _scan_dir("sfx")

    music_table = _build_table(music, existing, kind="music")
    sfx_table = _build_table(sfx, existing, kind="sfx")

    updated = _replace_section(original, SECTION_MUSIC, music_table)
    updated = _replace_section(updated, SECTION_SFX, sfx_table)

    if updated == original:
        print(f"OK: LICENSES.md already in sync ({len(music)} music, {len(sfx)} SFX).")
        return 0

    if args.check:
        print("CHANGES NEEDED. Run: python scripts/refresh_licenses.py")
        return 1

    LICENSE_MD.write_text(updated, encoding="utf-8")
    new_in_music = [f for f in music if f not in existing]
    new_in_sfx = [f for f in sfx if f not in existing]
    print(f"Updated LICENSES.md: {len(music)} music tracks, {len(sfx)} SFX.")
    if new_in_music:
        print(f"  + added {len(new_in_music)} music row(s) (Pixabay defaults — edit if source differs):")
        for f in new_in_music:
            print(f"      {f}")
    if new_in_sfx:
        print(f"  + added {len(new_in_sfx)} SFX row(s):")
        for f in new_in_sfx:
            print(f"      {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
