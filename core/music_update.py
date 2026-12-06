"""One-button background music update workflow.

Operator workflow:
  1. Drop new royalty-free tracks into ``assets/music_incoming/``.
  2. Run ``scripts/update_music.bat`` (double-click) or Telegram
     ``/music_update``.
  3. The app moves/renames tracks into ``assets/music/``, refreshes
     ``assets/LICENSES.md``, verifies license coverage and verifies
     music/SFX separation.

This module contains the reusable logic so CLI, BAT and Telegram use
exactly the same implementation.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from core.logger import logger


ROOT = Path(__file__).resolve().parent.parent
INCOMING = ROOT / "assets" / "music_incoming"
ACTIVE = ROOT / "assets" / "music"
LICENSES = ROOT / "assets" / "LICENSES.md"
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg"}
MIN_MUSIC_BYTES = 500_000


@dataclass
class MusicUpdateResult:
    ok: bool
    moved: list[tuple[str, str]] = field(default_factory=list)
    active_count: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    command_output: list[str] = field(default_factory=list)

    def summary_text(self) -> str:
        lines: list[str] = []
        lines.append("✅ Music update OK" if self.ok else "❌ Music update FAILED")
        lines.append(f"Active music tracks: {self.active_count}")
        if self.moved:
            lines.append("")
            lines.append(f"Moved {len(self.moved)} new track(s):")
            for src, dst in self.moved[:20]:
                lines.append(f"  - {src} → {dst}")
            if len(self.moved) > 20:
                lines.append(f"  ... +{len(self.moved) - 20} more")
        if self.warnings:
            lines.append("")
            lines.append("Warnings:")
            for w in self.warnings:
                lines.append(f"  - {w}")
        if self.errors:
            lines.append("")
            lines.append("Errors:")
            for e in self.errors:
                lines.append(f"  - {e}")
        return "\n".join(lines)


def _slug(text: str) -> str:
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    text = re.sub(r"[\s_-]+", "_", text)
    return text[:60] or "track"


def _read_tags(p: Path) -> dict[str, str]:
    try:
        from mutagen import File as MFile  # type: ignore
        mf = MFile(str(p))
        if not mf:
            return {}
        out: dict[str, str] = {}
        for key in ("title", "artist", "TIT2", "TPE1"):
            if key not in mf:
                continue
            value = mf[key]
            if hasattr(value, "text"):
                value = value.text
            if isinstance(value, list):
                value = value[0] if value else ""
            out[key.lower()] = str(value)
        return out
    except Exception:
        return {}


def _destination_for(src: Path) -> Path:
    tags = _read_tags(src)
    title = tags.get("title") or tags.get("tit2") or src.stem
    title = re.sub(r"\s*-?\s*\d{5,}\s*$", "", title).strip()
    stem = _slug(title or src.stem)
    suffix = src.suffix.lower()
    dst = ACTIVE / f"{stem}{suffix}"
    n = 2
    while dst.exists():
        dst = ACTIVE / f"{stem}_{n}{suffix}"
        n += 1
    return dst


def _run_py_script(script: str, *args: str) -> tuple[int, str]:
    cmd = [sys.executable, str(ROOT / "scripts" / script), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout.strip()


def _active_music_files() -> list[Path]:
    if not ACTIVE.exists():
        return []
    return sorted(
        p for p in ACTIVE.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )


def update_music(apply: bool = True) -> MusicUpdateResult:
    """Run the full update workflow.

    ``apply=False`` performs a preview: it does not move files and does
    not rewrite LICENSES.md, but still reports what would happen.
    """
    result = MusicUpdateResult(ok=True)
    INCOMING.mkdir(parents=True, exist_ok=True)
    ACTIVE.mkdir(parents=True, exist_ok=True)

    incoming = sorted(
        p for p in INCOMING.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )

    planned: list[tuple[Path, Path]] = [(p, _destination_for(p)) for p in incoming]
    if not apply:
        result.moved = [(src.name, dst.name) for src, dst in planned]
        result.active_count = len(_active_music_files())
        return result

    for src, dst in planned:
        try:
            shutil.move(str(src), str(dst))
            result.moved.append((src.name, dst.name))
        except Exception as e:
            result.ok = False
            result.errors.append(f"Could not move {src.name}: {e}")

    # Refresh LICENSES.md using the canonical script, not duplicate logic.
    rc, out = _run_py_script("refresh_licenses.py")
    if out:
        result.command_output.append(out)
    if rc != 0:
        result.ok = False
        result.errors.append(f"refresh_licenses.py failed with exit {rc}: {out}")

    # Verify LICENSES.md after refresh.
    rc, out = _run_py_script("verify_licenses.py")
    if out:
        result.command_output.append(out)
    if rc != 0:
        result.ok = False
        result.errors.append(f"verify_licenses.py failed with exit {rc}: {out}")

    active = _active_music_files()
    result.active_count = len(active)
    small = [p.name for p in active if p.stat().st_size < MIN_MUSIC_BYTES]
    if small:
        result.ok = False
        result.errors.append(
            f"{len(small)} file(s) in assets/music are < 500 KB and may be treated as SFX: "
            + ", ".join(small[:10])
        )

    if not active:
        result.ok = False
        result.errors.append("assets/music has no audio files")

    if result.ok:
        logger.info(
            f"music_update: OK moved={len(result.moved)} active={result.active_count}"
        )
    else:
        logger.warning(
            f"music_update: FAILED errors={result.errors} warnings={result.warnings}"
        )
    return result
