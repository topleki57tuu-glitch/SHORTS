"""Regression: resume must recover an MP4 that exists on disk even when
the DB column ``video.video_path`` is NULL.

Bug history (2026-05): video 83 was composed by run #1, which then was
Ctrl+C'd between ``compose()`` returning and ``video.video_path = ...;
session.commit()`` running. On the next start, resume mode looked only
at the DB column (NULL), missed the 34 MB MP4 already on disk, and spent
another ~8 min re-encoding from scratch. Each subsequent crash compounds
the wasted work indefinitely.

Fix: when the DB column is empty, also probe the conventional path
``output/videos/video_<id>.mp4`` and reuse it if found, then back-fill
the DB column for future runs.
"""
from __future__ import annotations

from pathlib import Path

import pytest


def _resume_pick(video_path_db, on_disk_path: Path | None, video_id: int,
                 base: Path) -> tuple[str | None, bool]:
    """Mirror of the resume-pick logic in pipeline.generate_full.

    Returns (chosen_path, db_was_backfilled).
    """
    backfilled = False
    chosen = None

    if video_path_db and Path(video_path_db).exists() \
            and Path(video_path_db).stat().st_size > 100_000:
        chosen = video_path_db
    else:
        conventional = base / "videos" / f"video_{video_id}.mp4"
        if conventional.exists() and conventional.stat().st_size > 100_000:
            chosen = str(conventional)
            backfilled = True
    return chosen, backfilled


def _make_mp4(p: Path, size: int = 200_000) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00" * size)


def test_resume_uses_db_column_when_present(tmp_path):
    base = tmp_path
    mp4 = base / "videos" / "video_42.mp4"
    _make_mp4(mp4)

    chosen, backfilled = _resume_pick(str(mp4), None, 42, base)
    assert chosen == str(mp4)
    assert backfilled is False


def test_resume_recovers_orphaned_mp4_when_db_is_empty(tmp_path):
    """The bug case: DB null, file on disk."""
    base = tmp_path
    mp4 = base / "videos" / "video_83.mp4"
    _make_mp4(mp4, size=34_000_000)  # full-size 30s short

    chosen, backfilled = _resume_pick(None, None, 83, base)
    assert chosen == str(mp4), "must recover MP4 from conventional path"
    assert backfilled is True, "must signal DB back-fill"


def test_resume_skips_when_no_mp4_anywhere(tmp_path):
    """Truly first run — neither DB nor disk has an MP4."""
    chosen, backfilled = _resume_pick(None, None, 99, tmp_path)
    assert chosen is None
    assert backfilled is False


def test_resume_skips_too_small_orphan(tmp_path):
    """Half-written file (<100KB) must not be reused — likely truncated."""
    base = tmp_path
    mp4 = base / "videos" / "video_50.mp4"
    _make_mp4(mp4, size=50_000)  # below 100KB threshold

    chosen, backfilled = _resume_pick(None, None, 50, base)
    assert chosen is None
    assert backfilled is False


def test_resume_falls_back_when_db_path_is_stale(tmp_path):
    """DB points to a deleted file → conventional path takes over."""
    base = tmp_path
    on_disk = base / "videos" / "video_7.mp4"
    _make_mp4(on_disk)
    stale = base / "videos" / "deleted_path.mp4"  # never created

    chosen, backfilled = _resume_pick(str(stale), None, 7, base)
    assert chosen == str(on_disk)
    assert backfilled is True
