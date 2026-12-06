"""
Regression tests for the SFX-in-music-folder bug.

Videos 101 and 102 shipped with effectively no background music because
``dragon_studio_whoosh_cinematic.mp3`` (a 66 KB sound-effect) was sitting
in ``assets/music/`` and the random picker selected it. Sidechain ducking
truncated the output to 2.12s; the flat-volume fallback played 2 seconds
of "whoosh" looped over a 30-second narration.

The fix in ``core/video_composer.py`` filters ``music_files`` by file
size, dropping anything under ``MUSIC_MIN_FILE_BYTES`` (default 500 KB)
which excludes typical SFX while keeping all real music tracks.

We don't import the heavy video_composer here — we re-implement the
single ``music_files`` filter inline, mirroring the production code.
That keeps the test fast and decoupled from MoviePy / ImageIO imports.
"""
from __future__ import annotations

from pathlib import Path

import pytest


def _build_music_pool(music_dir: Path, min_bytes: int) -> list[Path]:
    """Mirror of the filter in ``video_composer.py`` lines 1063-1080."""
    out: list[Path] = []
    if not music_dir.exists():
        return out
    for f in music_dir.iterdir():
        if f.suffix.lower() not in (".mp3", ".wav", ".m4a", ".ogg"):
            continue
        try:
            if f.stat().st_size < min_bytes:
                continue
        except OSError:
            continue
        out.append(f)
    return out


@pytest.fixture()
def music_dir(tmp_path):
    d = tmp_path / "music"
    d.mkdir()
    return d


def _write(p: Path, size_bytes: int):
    p.write_bytes(b"\x00" * size_bytes)


def test_filters_out_sfx_sized_files(music_dir):
    _write(music_dir / "real_music.mp3", 2_000_000)        # 2 MB — real track
    _write(music_dir / "whoosh_cinematic.mp3", 66_000)     # 66 KB — SFX
    _write(music_dir / "simple_whoosh.mp3", 18_000)        # 18 KB — SFX
    _write(music_dir / "epic_score.mp3", 5_000_000)        # 5 MB — real track

    pool = _build_music_pool(music_dir, min_bytes=500_000)

    names = sorted(p.name for p in pool)
    assert names == ["epic_score.mp3", "real_music.mp3"], (
        f"SFX files must be excluded; got {names}"
    )


def test_keeps_real_music_at_threshold(music_dir):
    """A track at exactly the threshold must be kept (≥, not >)."""
    _write(music_dir / "boundary.mp3", 500_000)
    _write(music_dir / "just_below.mp3", 499_999)

    pool = _build_music_pool(music_dir, min_bytes=500_000)
    assert [p.name for p in pool] == ["boundary.mp3"]


def test_ignores_non_audio_extensions(music_dir):
    _write(music_dir / "real_music.mp3", 2_000_000)
    _write(music_dir / "license.txt", 5_000_000)        # huge but not audio
    _write(music_dir / "thumbnail.png", 1_500_000)

    pool = _build_music_pool(music_dir, min_bytes=500_000)
    assert [p.name for p in pool] == ["real_music.mp3"]


def test_empty_dir_returns_empty_list(music_dir):
    assert _build_music_pool(music_dir, min_bytes=500_000) == []


def test_missing_dir_returns_empty_list(tmp_path):
    assert _build_music_pool(tmp_path / "does_not_exist", min_bytes=500_000) == []


def test_production_assets_music_has_no_sfx_residue():
    """Belt-and-braces: the real ``assets/music`` folder must not contain
    any files small enough to be SFX. Catches a future operator dropping
    a whoosh into the music dir without realising the consequences."""
    repo_root = Path(__file__).resolve().parent.parent
    music_dir = repo_root / "assets" / "music"
    if not music_dir.exists():
        pytest.skip("assets/music not present in this checkout")

    too_small = [
        f for f in music_dir.iterdir()
        if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")
        and f.stat().st_size < 500_000
    ]
    assert too_small == [], (
        f"SFX-sized files in assets/music/ — move them to assets/sfx/: "
        f"{[f.name for f in too_small]}"
    )
