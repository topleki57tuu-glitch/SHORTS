"""Tests for core.merch_overlay."""
import numpy as np

from core import merch_overlay
from config import settings


class _StubClip:
    def __init__(self, frame, *args, **kwargs):
        self.frame = frame
        self.start = 0.0
        self.duration = 1.0
        self.position = (0, 0)

    def set_start(self, t):
        self.start = t
        return self

    def set_duration(self, d):
        self.duration = d
        return self

    def set_position(self, p):
        self.position = p
        return self

    def crossfadein(self, _):
        return self

    def crossfadeout(self, _):
        return self


def test_disabled_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "MERCH_OVERLAY_ENABLED", False)
    out = merch_overlay.build_overlay(
        ImageClip=_StubClip, video_w=1080, video_h=1920, duration_s=30.0,
        label="MyMerch",
    )
    assert out is None


def test_no_label_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "MERCH_OVERLAY_ENABLED", True)
    monkeypatch.setattr(settings, "MERCH_PRODUCT_NAME", "")
    out = merch_overlay.build_overlay(
        ImageClip=_StubClip, video_w=1080, video_h=1920, duration_s=30.0,
    )
    assert out is None


def test_short_duration_returns_none(monkeypatch):
    monkeypatch.setattr(settings, "MERCH_OVERLAY_ENABLED", True)
    out = merch_overlay.build_overlay(
        ImageClip=_StubClip, video_w=1080, video_h=1920, duration_s=3.0,
        label="X",
    )
    assert out is None


def test_pill_built_correctly(monkeypatch):
    monkeypatch.setattr(settings, "MERCH_OVERLAY_ENABLED", True)
    out = merch_overlay.build_overlay(
        ImageClip=_StubClip, video_w=1080, video_h=1920, duration_s=30.0,
        label="My T-Shirt",
    )
    assert out is not None
    assert out.duration > 1.0
    assert out.start > 0
    # Frame is RGBA numpy array
    assert isinstance(out.frame, np.ndarray)
    assert out.frame.shape[2] == 4
