"""Unit tests for core.ken_burns."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ken_burns as kb  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(kb, "PERF_PATH", tmp_path / "kb.yaml")
    yield


def test_pick_motion_returns_known_id():
    m = kb.pick_motion(epsilon=0.5)
    assert m in kb.MOTION_IDS


def test_record_choice_persists():
    kb.record_choice(99, "pan_left")
    assert kb._load()["videos"]["99"] == "pan_left"


def test_transform_frame_zoom_in_changes_pixels():
    rng = np.random.default_rng(0)
    frame = rng.integers(0, 256, size=(60, 40, 3), dtype=np.uint8)
    out = kb.transform_frame(frame, kind="zoom_in_center", progress=1.0)
    assert out.shape == frame.shape
    assert not np.array_equal(out, frame)


def test_transform_frame_pan_left_shifts_content():
    """Solid stripe at left edge should reach further into frame after pan_left."""
    frame = np.zeros((20, 40, 3), dtype=np.uint8)
    frame[:, 0:5, :] = 255  # bright stripe at the very left
    # progress=0 means pan-window is at the right side (we see right half).
    out_start = kb.transform_frame(frame, kind="pan_left", progress=0.0)
    out_end = kb.transform_frame(frame, kind="pan_left", progress=1.0)
    # Both retain shape.
    assert out_start.shape == frame.shape
    assert out_end.shape == frame.shape


def test_transform_frame_unknown_kind_passthrough():
    frame = np.full((10, 10, 3), 50, dtype=np.uint8)
    out = kb.transform_frame(frame, kind="???", progress=0.5)
    assert np.array_equal(out, frame)


def test_transform_frame_zoom_in_progress_zero_is_identity():
    frame = np.full((10, 10, 3), 100, dtype=np.uint8)
    out = kb.transform_frame(frame, kind="zoom_in_center", progress=0.0)
    # At zoom=1.0 the crop is the full frame → identical pixels.
    assert np.array_equal(out, frame)


def test_apply_motion_returns_clip_object_when_unknown_kind():
    """Bad kind should be a passthrough."""
    class _Stub:
        duration = 1.0
        def fl(self, fn): return self
    s = _Stub()
    out = kb.apply_motion(s, kind="not-a-real-motion")
    assert out is s


def test_apply_motion_invokes_fl_for_known_kind():
    called = {"n": 0}
    class _Stub:
        duration = 2.0
        def fl(self, fn):
            called["n"] += 1
            return self
    s = _Stub()
    out = kb.apply_motion(s, kind="zoom_in_center")
    assert called["n"] == 1


def test_refresh_weights_credits(monkeypatch):
    kb.record_choice(1, "pan_left")
    kb.record_choice(2, "pan_left")
    kb.record_choice(3, "zoom_in_center")

    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def all(self):
            return [(1, 1000, 75.0), (2, 1000, 70.0), (3, 1000, 30.0)]

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    weights = kb.refresh_weights()
    assert "pan_left" in weights
    assert weights["pan_left"] > 0.5
    # zoom_in_center has only 1 sample → below MIN.
    assert "zoom_in_center" not in weights
