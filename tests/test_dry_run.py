"""Tests for dry-run publish gate.

The contract being pinned:

  1. ``is_dry_run()`` reads settings live — toggling at runtime works.
  2. ``mock_upload()`` returns a synthetic id that downstream code can
     persist without crashing, and copies the source video to a
     predictable preview dir.
  3. ``youtube_publisher.upload`` short-circuits when dry-run is on
     and NEVER constructs a Google service (no OAuth, no network).
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from core import dry_run as dr


@pytest.fixture
def isolated_dryrun_dir(tmp_path, monkeypatch):
    """Re-route the dry-run output directory so tests don't pollute
    the operator's real ``output/dryrun/`` folder."""
    monkeypatch.setattr(dr, "DRYRUN_OUTPUT_DIR", tmp_path / "dryrun")
    return tmp_path


def test_is_dry_run_reflects_settings_live(monkeypatch):
    """Live read — no caching. A runtime toggle must take effect on
    the very next call (the publish task may run minutes after start)."""
    from config import settings
    monkeypatch.setattr(settings, "DRY_RUN_PUBLISH", False)
    assert dr.is_dry_run() is False
    monkeypatch.setattr(settings, "DRY_RUN_PUBLISH", True)
    assert dr.is_dry_run() is True


def test_mock_upload_returns_synthetic_id(isolated_dryrun_dir):
    """The id format must be greppable AND distinguishable from real
    YT video ids (real ids are 11 url-safe-base64 chars, never start
    with 'DRYRUN-' followed by digits)."""
    src = isolated_dryrun_dir / "video_42.mp4"
    src.write_bytes(b"fake-mp4-bytes")

    mock_id = dr.mock_upload(str(src), title="test")

    assert mock_id.startswith("DRYRUN-")
    # Distinguishable from real IDs.
    assert "-" in mock_id  # real YT ids never contain '-' after first char


def test_mock_upload_copies_file_to_preview_dir(isolated_dryrun_dir):
    src = isolated_dryrun_dir / "video_42.mp4"
    src.write_bytes(b"contents-of-video-42")

    dr.mock_upload(str(src), title="test")

    dst = dr.DRYRUN_OUTPUT_DIR / "video_42.mp4"
    assert dst.exists()
    assert dst.read_bytes() == b"contents-of-video-42"


def test_mock_upload_overwrites_previous_preview(isolated_dryrun_dir):
    """Re-running dry-run on the same video must REPLACE the old
    preview, not stack copies. Otherwise output/dryrun/ grows unbounded."""
    src = isolated_dryrun_dir / "video_42.mp4"

    src.write_bytes(b"v1")
    dr.mock_upload(str(src), title="test")
    src.write_bytes(b"v2")
    dr.mock_upload(str(src), title="test")

    files = list(dr.DRYRUN_OUTPUT_DIR.glob("video_42*"))
    assert len(files) == 1
    assert files[0].read_bytes() == b"v2"


def test_mock_upload_handles_missing_source_gracefully(isolated_dryrun_dir):
    """If the file doesn't exist (bug upstream / test condition), the
    mock must still return an id — the dry-run is supposed to
    minimise side effects, including 'crashing the pipeline'."""
    fake_path = isolated_dryrun_dir / "does_not_exist.mp4"
    out = dr.mock_upload(str(fake_path), title="x")
    assert out.startswith("DRYRUN-")


def test_youtube_upload_short_circuits_when_dry_run(
        isolated_dryrun_dir, monkeypatch):
    """The integration test: ``YouTubePublisher.upload`` MUST NOT touch
    the Google service when dry-run is on. This is the property that
    makes dry-run safe — even a misconfigured OAuth token can't leak
    a real upload."""
    from config import settings
    monkeypatch.setattr(settings, "DRY_RUN_PUBLISH", True)

    src = isolated_dryrun_dir / "video_99.mp4"
    src.write_bytes(b"xxx")

    from core.youtube_publisher import YouTubePublisher

    pub = YouTubePublisher()
    # If short-circuit fails, ``_get_service`` runs — we'd see an
    # OAuth file error or a network call. Patch it to raise so we
    # KNOW dry-run prevented entry.
    def _explode():
        raise AssertionError(
            "youtube_publisher reached _get_service() despite dry-run"
        )
    monkeypatch.setattr(pub, "_get_service", _explode)

    out = pub.upload(str(src), title="hello")

    assert out.startswith("DRYRUN-")


def test_status_summary_lists_preview_files(isolated_dryrun_dir):
    dr.DRYRUN_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (dr.DRYRUN_OUTPUT_DIR / "video_1.mp4").write_bytes(b"a")
    (dr.DRYRUN_OUTPUT_DIR / "video_2.mp4").write_bytes(b"b")

    info = dr.status_summary()
    assert "enabled" in info
    assert info["preview_files"] == ["video_1.mp4", "video_2.mp4"]
