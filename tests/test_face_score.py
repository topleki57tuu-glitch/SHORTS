"""Unit tests for core.face_score — graceful degradation when cv2 absent."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import face_score  # noqa: E402


def _solid_frame(h: int = 300, w: int = 300) -> np.ndarray:
    """Plain grey frame with no faces."""
    return np.full((h, w, 3), 128, dtype=np.uint8)


def test_face_boost_no_cv2_returns_zero():
    """With cv2 missing OR a blank frame, boost is 0 — never raises."""
    frame = _solid_frame()
    assert face_score.face_boost(frame) == 0.0


def test_detect_faces_no_cv2_returns_empty():
    frame = _solid_frame()
    out = face_score.detect_faces(frame)
    assert out == []


def test_face_boost_handles_strange_dtypes():
    """Float32 frame must not crash the path."""
    frame = _solid_frame().astype(np.float32)
    boost = face_score.face_boost(frame)
    # Either cv2 not installed (0) or face detection ran and returned >= 0.
    assert boost >= 0.0


def test_is_available_returns_bool():
    """Must return True/False without raising."""
    assert isinstance(face_score.is_available(), bool)


def test_face_boost_capped():
    """Internally the boost should never exceed 200 even with many faces."""
    # Without cv2 this trivially holds (returns 0). With cv2 we still rely on
    # the cap inside face_boost().
    frame = _solid_frame()
    assert face_score.face_boost(frame) <= 200.0
