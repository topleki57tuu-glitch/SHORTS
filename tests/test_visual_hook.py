"""Unit tests for core.visual_hook."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import visual_hook as vh  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(vh, "PERF_PATH", tmp_path / "vh.yaml")
    yield


def test_pick_variant_returns_known_id():
    v = vh.pick_variant(epsilon=0.5)
    assert v in vh.VARIANT_IDS


def test_record_choice_persists():
    vh.record_choice(11, "zoom_pulse")
    d = vh._load()
    assert d["videos"]["11"] == "zoom_pulse"


def test_build_frames_static_returns_one_frame():
    frames = vh.build_frames(
        "static_pop", "Hook text", width=200, height=400, duration_s=0.4
    )
    assert len(frames) == 1
    img, dur = frames[0]
    assert isinstance(img, np.ndarray)
    assert img.shape[:2] == (400, 200)
    assert dur == 0.4


def test_build_frames_flash_invert_alternates():
    frames = vh.build_frames(
        "flash_invert", "Hook", width=120, height=240, duration_s=0.4
    )
    assert len(frames) >= 4
    total_dur = sum(d for _, d in frames)
    assert abs(total_dur - 0.4) < 0.01


def test_build_frames_slide_in_progresses():
    frames = vh.build_frames(
        "slide_in_text", "Hook", width=120, height=240, duration_s=0.4
    )
    assert len(frames) >= 4
    # Last frame is the centred final.
    last_img = frames[-1][0]
    assert last_img.shape[:2] == (240, 120)


def test_build_frames_split_diag_one_frame():
    frames = vh.build_frames(
        "split_diag", "Hook", width=120, height=240, duration_s=0.4
    )
    assert len(frames) == 1


def test_build_frames_unknown_falls_back():
    frames = vh.build_frames(
        "nonsense_variant", "x", width=80, height=160, duration_s=0.3,
    )
    assert len(frames) == 1


def test_choose_and_build_records(monkeypatch):
    monkeypatch.setattr(vh, "pick_variant", lambda epsilon=0.0: "split_diag")
    variant, frames = vh.choose_and_build(
        "hello", width=80, height=160, duration_s=0.3, video_id=42
    )
    assert variant == "split_diag"
    assert len(frames) == 1
    assert vh._load()["videos"]["42"] == "split_diag"


def test_refresh_weights_credits_retention(monkeypatch):
    vh.record_choice(1, "static_pop")
    vh.record_choice(2, "static_pop")
    vh.record_choice(3, "zoom_pulse")

    class _StubSession:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def all(self):
            # (id, views, retention_pct)
            return [(1, 1000, 80.0), (2, 1000, 70.0), (3, 1000, 30.0)]

    class _StubDB:
        def get_session(self): return _StubSession()

    import core.db
    monkeypatch.setattr(core.db, "db", _StubDB())
    weights = vh.refresh_weights()
    assert "static_pop" in weights
    # zoom_pulse only has one sample -> below MIN_SAMPLES, skipped.
    assert "zoom_pulse" not in weights
    assert weights["static_pop"] > 0.5
