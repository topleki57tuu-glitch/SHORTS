"""Unit tests for core.transitions."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import transitions as tr  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(tr, "PERF_PATH", tmp_path / "tr.yaml")
    yield


def test_pick_transition_returns_known_id():
    t = tr.pick_transition(epsilon=0.5)
    assert t in tr.TRANSITION_IDS


def test_record_choice_persists():
    tr.record_choice(7, "whip_blur")
    d = tr._load()
    assert d["videos"]["7"] == "whip_blur"


def test_whip_blur_frame_no_op_zero_intensity():
    f = np.full((10, 20, 3), 100, dtype=np.uint8)
    out = tr.whip_blur_frame(f, intensity=0.0)
    assert np.array_equal(out, f)


def test_whip_blur_frame_blurs_at_intensity():
    f = np.zeros((10, 20, 3), dtype=np.uint8)
    f[:, 5:6, :] = 255  # one bright vertical band
    out = tr.whip_blur_frame(f, intensity=1.0)
    # Blur should spread the brightness across more columns.
    bright_cols_in = (f.sum(axis=(0, 2)) > 0).sum()
    bright_cols_out = (out.sum(axis=(0, 2)) > 0).sum()
    assert bright_cols_out > bright_cols_in


def test_zoom_frame_no_op_at_one():
    f = np.random.randint(0, 256, size=(10, 20, 3), dtype=np.uint8)
    out = tr.zoom_frame(f, scale=1.0)
    assert np.array_equal(out, f)


def test_zoom_frame_in_keeps_shape():
    f = np.random.randint(0, 256, size=(20, 30, 3), dtype=np.uint8)
    out = tr.zoom_frame(f, scale=1.2)
    assert out.shape == f.shape


def test_assemble_with_transitions_single_clip_returns_clip():
    fake_clips = [object()]
    out = tr.assemble_with_transitions(
        fake_clips, kind="cut", concatenate_videoclips=lambda *a, **kw: None,
    )
    assert out is fake_clips[0]


def test_assemble_with_transitions_calls_concat_for_multi():
    """Even with a 'cut' transition, multi-clip path must call concat."""
    called = {"n": 0}

    def _concat(clips, method=None):
        called["n"] += 1
        return clips

    res = tr.assemble_with_transitions(
        [object(), object(), object()], kind="cut",
        concatenate_videoclips=_concat,
    )
    assert called["n"] == 1
    assert isinstance(res, list)


def test_apply_transition_cut_passthrough():
    out, in_ = "OUT", "IN"
    a, b = tr.apply_transition(out, in_, kind="cut", dur=0.2)
    assert a == "OUT"
    assert b == "IN"


def test_refresh_weights_credits_retention(monkeypatch):
    tr.record_choice(1, "whip_blur")
    tr.record_choice(2, "whip_blur")
    tr.record_choice(3, "cut")

    class _Sess:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *args): return self
        def all(self):
            return [(1, 1000, 80.0), (2, 1000, 70.0), (3, 1000, 30.0)]

    class _DB:
        def get_session(self): return _Sess()

    import core.db
    monkeypatch.setattr(core.db, "db", _DB())
    weights = tr.refresh_weights()
    assert "whip_blur" in weights
    # cut has only 1 sample → below MIN_SAMPLES.
    assert "cut" not in weights
