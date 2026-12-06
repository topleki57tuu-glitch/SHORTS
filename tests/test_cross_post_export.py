"""Unit tests for core.cross_post_export (CI)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import cross_post_export as cp  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "EXPORT_ROOT", tmp_path / "cross_post")
    yield


def test_build_captions_includes_hashtags():
    out = cp.build_captions(
        title="Python в 2026: что меняется",
        topic="Python обучение разработка",
    )
    assert "#fyp" in out["tiktok"]
    assert "#reels" in out["reels"]
    assert "Python" in out["tiktok"]
    assert "#python" in out["tiktok"].lower()


def test_build_captions_strips_shorts_tag():
    out = cp.build_captions(title="My Short #Shorts", topic="topic")
    assert "#shorts" not in out["tiktok"].lower().split("\n", 1)[0]


def test_build_captions_caps_length():
    huge = "x" * 5000
    out = cp.build_captions(title=huge, topic="topic", description=huge)
    assert len(out["tiktok"]) <= 2200
    assert len(out["reels"]) <= 2200


def test_export_creates_bundle(tmp_path, monkeypatch):
    src = tmp_path / "video.mp4"
    src.write_bytes(b"fake mp4 bytes")
    # Avoid Telegram side-effects.
    monkeypatch.setattr(cp, "_notify_owner", lambda *a, **k: None)
    folder = cp.export(
        video_id=42,
        video_path=str(src),
        title="Cool Short",
        topic="ai python",
        youtube_url="https://youtu.be/abc",
    )
    assert folder is not None
    assert (folder / "video.mp4").exists()
    assert (folder / "tiktok.txt").exists()
    assert (folder / "reels.txt").exists()
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["video_id"] == 42
    assert meta["youtube_url"] == "https://youtu.be/abc"


def test_export_returns_none_on_missing_source(monkeypatch):
    monkeypatch.setattr(cp, "_notify_owner", lambda *a, **k: None)
    out = cp.export(
        video_id=99, video_path="/no/such/file.mp4",
        title="x", topic="y",
    )
    assert out is None


def test_topic_hashtags_dedup_and_min_length():
    tags = cp._topic_hashtags("python python crypto js", max_n=5)
    # Min length is 4 → 'js' filtered; 'python' deduped.
    assert "#python" in tags
    assert "#crypto" in tags
    assert "#js" not in tags
    assert tags.count("#python") == 1
