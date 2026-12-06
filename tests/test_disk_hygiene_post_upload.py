"""
Tests for post-upload cleanup helpers in `core.disk_hygiene`:

  - cleanup_video_artifacts: per-video deletion with grace + keep_mp4
  - post_upload_sweep:       DB-driven walk over PUBLISHED videos
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest


def _touch(p: Path, *, age_hours: float = 0.0, size: int = 100) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    if age_hours > 0:
        past = time.time() - age_hours * 3600
        os.utime(p, (past, past))
    return p


def _seed_video_files(root: Path, vid: int, *, age_hours: float = 0) -> dict[str, Path]:
    """Lay down one file per per-video pattern so deletion logic has
    something to walk."""
    files = {
        "mp4":     root / "output" / "videos" / f"video_{vid}.mp4",
        "wav":     root / "output" / "audio" / f"video_{vid}.wav",
        "words":   root / "output" / "audio" / f"video_{vid}.words.json",
        "cards":   root / "output" / "audio" / f"video_{vid}.code_cards.json",
        "srt":     root / "output" / "captions" / f"video_{vid}.srt",
        "thumb":   root / "output" / "thumbnails" / f"video_{vid}_v1.png",
        "tw":      root / "output" / "broll" / f"typewriter_{vid}_s2.mp4",
        "pexels":  root / "output" / "pexels" / f"pexels_{vid}_s3.mp4",
        "prebake": root / "output" / "videos" / f"_bg_prebake_{vid}.mp4",
    }
    for f in files.values():
        _touch(f, age_hours=age_hours, size=2048)
    return files


def test_cleanup_video_artifacts_removes_all_per_video_files(tmp_path, monkeypatch):
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))

    files = _seed_video_files(tmp_path, vid=42, age_hours=2)
    res = disk_hygiene.cleanup_video_artifacts(42, grace_hours=0, apply=True)

    assert res["files"] >= len(files), (
        f"expected ≥{len(files)} deletions, got {res['files']}"
    )
    for label, p in files.items():
        assert not p.exists(), f"{label} still exists: {p}"
    assert res["freed_bytes"] >= len(files) * 2048
    assert res["errors"] == 0


def test_cleanup_dry_run_doesnt_delete(tmp_path, monkeypatch):
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    files = _seed_video_files(tmp_path, vid=7)

    res = disk_hygiene.cleanup_video_artifacts(7, apply=False)

    assert res["files"] >= 1
    for p in files.values():
        assert p.exists(), f"dry-run touched {p.name}"


def test_grace_skips_recent_files(tmp_path, monkeypatch):
    """Files mtime'd within the grace window must be preserved."""
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))

    # All seeded files are fresh (age 0). With a 24h grace window every
    # one of them must be skipped.
    files = _seed_video_files(tmp_path, vid=99, age_hours=0)
    res = disk_hygiene.cleanup_video_artifacts(99, grace_hours=24, apply=True)

    assert res["files"] == 0
    assert res["skipped_grace"] >= len(files)
    for p in files.values():
        assert p.exists()


def test_keep_final_mp4_preserves_only_the_deliverable(tmp_path, monkeypatch):
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    files = _seed_video_files(tmp_path, vid=11, age_hours=2)

    res = disk_hygiene.cleanup_video_artifacts(
        11, grace_hours=0, keep_final_mp4=True, apply=True
    )

    # The final MP4 stays.
    assert files["mp4"].exists()
    # Bulky scene sources are gone.
    for k in ("wav", "tw", "pexels", "prebake"):
        assert not files[k].exists(), f"{k} should be deleted"
    assert res["files"] >= 5


def test_cleanup_other_videos_untouched(tmp_path, monkeypatch):
    """Cleaning video 1 must not touch files of video 2."""
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    f1 = _seed_video_files(tmp_path, vid=1, age_hours=2)
    f2 = _seed_video_files(tmp_path, vid=2, age_hours=2)

    disk_hygiene.cleanup_video_artifacts(1, grace_hours=0, apply=True)

    for p in f1.values():
        assert not p.exists()
    for p in f2.values():
        assert p.exists(), f"video 2 file destroyed: {p}"


def test_cleanup_handles_missing_files_gracefully(tmp_path, monkeypatch):
    """No files for video — no errors, no deletions."""
    from core import disk_hygiene
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))
    res = disk_hygiene.cleanup_video_artifacts(99999, grace_hours=0, apply=True)
    assert res == {
        "video_id": 99999,
        "files": 0,
        "freed_bytes": 0,
        "skipped_grace": 0,
        "errors": 0,
    }


# ---- post_upload_sweep (DB-driven) ----

def test_post_upload_sweep_only_touches_published_past_grace(tmp_path, monkeypatch):
    """The DB walk picks up PUBLISHED videos with published_at older
    than the grace window, and leaves everything else alone."""
    from datetime import timedelta
    from core import disk_hygiene
    from core.models import utcnow
    monkeypatch.setattr(disk_hygiene.settings, "PROJECT_ROOT", str(tmp_path))

    # Stub the DB walk so we don't depend on the real schema. The
    # function reads (id, published_at) tuples from a session.query;
    # we hand back two rows: one published 48h ago, one published now.
    captured = []

    class _StubQuery:
        def filter(self, *args, **kwargs):
            return self
        def all(self):
            return [
                (101, utcnow() - timedelta(hours=48)),  # past grace
                (202, utcnow()),                         # within grace
            ]

    class _StubSession:
        def query(self, *args, **kwargs):
            return _StubQuery()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class _StubDB:
        def get_session(self): return _StubSession()

    import core.disk_hygiene as dh
    monkeypatch.setattr("core.db.db", _StubDB())

    # Seed disk for both videos.
    files_old = _seed_video_files(tmp_path, vid=101, age_hours=2)
    files_new = _seed_video_files(tmp_path, vid=202, age_hours=2)

    # Replace cleanup_video_artifacts with a spy so we can assert which
    # videos got cleaned without depending on per-pattern globbing.
    orig = dh.cleanup_video_artifacts
    def _spy(vid, **kw):
        captured.append(vid)
        return orig(vid, **kw)
    monkeypatch.setattr(dh, "cleanup_video_artifacts", _spy)

    res = dh.post_upload_sweep(grace_hours=24.0, apply=True)

    assert 101 in captured, "old video must be cleaned"
    assert 202 not in captured, "fresh video must be kept"
    assert res["videos"] >= 1
    # Sanity that the old files are actually gone.
    for p in files_old.values():
        assert not p.exists()
    # New video files untouched.
    for p in files_new.values():
        assert p.exists()
