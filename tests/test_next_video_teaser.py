"""Tests for DF — next-video teaser overlay."""
from PIL import Image

from core import next_video_teaser as nvt


def test_render_teaser_returns_correct_shape():
    frames = [Image.new("RGB", (640, 360), (i * 30, 100, 200)) for i in range(3)]
    arr = nvt.render_teaser(
        frames=frames, title="Hello",
        width=1080, height=1920,
    )
    assert arr.shape == (1920, 1080, 4)
    assert arr.dtype.name == "uint8"


def test_render_teaser_handles_empty_frames():
    arr = nvt.render_teaser(
        frames=[], title="Test",
        width=1080, height=1920,
    )
    # Empty frames -> fully transparent canvas.
    assert arr.shape == (1920, 1080, 4)
    assert arr[:, :, 3].max() == 0


def test_render_teaser_handles_one_frame():
    frames = [Image.new("RGB", (640, 360), (255, 0, 0))]
    arr = nvt.render_teaser(
        frames=frames, title="Solo",
        width=1080, height=1920,
    )
    assert arr.shape == (1920, 1080, 4)


def test_pick_source_returns_none_on_empty_db(monkeypatch):
    """When DB query fails / no published videos exist, returns None."""
    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, n): return self
        def all(self): return []

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    out = nvt._pick_source(current_video_id=42)
    assert out is None


def test_build_overlay_short_duration_skipped():
    """Videos shorter than teaser_dur+1s should skip the overlay."""

    class _IC:
        def __init__(self, *a, **k): pass

    out = nvt.build_overlay(
        ImageClip=_IC, video_id=1,
        width=1080, height=1920,
        duration_s=2.0, teaser_dur=1.6,
    )
    assert out is None
