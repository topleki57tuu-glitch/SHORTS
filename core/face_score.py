"""
Face-aware thumbnail scoring.

YouTube CTR studies (Mr. Beast et al.) consistently show **2-3x lift**
when a thumbnail has a recognizable human face — the eye is wired to
detect them. This module scores a frame for the presence and prominence
of faces using OpenCV's Haar cascade (the smallest off-the-shelf face
detector that ships with cv2 itself, ~900KB XML).

Graceful degradation: when `cv2` isn't installed (default in this repo),
`face_boost()` returns 0 and the thumbnail picker behaves exactly as
before. Installing `opencv-python-headless` later automatically enables
the boost without code changes.

Optional install:
    pip install opencv-python-headless
"""
from __future__ import annotations

import threading
from functools import lru_cache
from typing import Any

from core.logger import logger


_lock = threading.Lock()
_cv2: Any = None
_cascade: Any = None
_warned: bool = False


def _try_import_cv2():
    """Lazily import cv2 once. Records whether the cascade is usable."""
    global _cv2, _cascade, _warned
    with _lock:
        if _cv2 is not None or _warned:
            return _cv2, _cascade
        try:
            import cv2  # type: ignore
            cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            cascade = cv2.CascadeClassifier(cascade_path)
            if cascade.empty():
                logger.debug("face_score: cascade XML failed to load; disabling")
                _warned = True
                return None, None
            _cv2 = cv2
            _cascade = cascade
            logger.info("face_score: cv2 + haar-cascade loaded; CTR boost active")
            return _cv2, _cascade
        except Exception as e:
            logger.debug(f"face_score: cv2 unavailable ({e}); face boost disabled")
            _warned = True
            return None, None


def detect_faces(rgb_frame) -> list[tuple[int, int, int, int]]:
    """Return list of (x, y, w, h) bounding boxes for faces. Empty if none / no cv2."""
    cv2, cascade = _try_import_cv2()
    if cv2 is None:
        return []
    try:
        # rgb_frame is (H, W, 3) uint8 from moviepy. cv2 wants BGR or grayscale.
        gray = cv2.cvtColor(rgb_frame, cv2.COLOR_RGB2GRAY)
        faces = cascade.detectMultiScale(
            gray,
            scaleFactor=1.15,
            minNeighbors=5,
            minSize=(80, 80),  # ignore tiny background faces
        )
        return [tuple(int(v) for v in box) for box in faces]  # type: ignore[misc]
    except Exception as e:
        logger.debug(f"face_score.detect_faces failed: {e}")
        return []


def face_boost(rgb_frame) -> float:
    """Return an additive thumbnail-score boost (0..200) reflecting face presence.

    Heuristic:
      - 0 faces      -> 0
      - 1 small face -> +40
      - 1 large face -> +120 (close-up, ideal)
      - multiple     -> capped at +200 (busy/group thumbnails still win modestly)

    "Large" = bbox covers >= 8% of frame area.
    """
    boxes = detect_faces(rgb_frame)
    if not boxes:
        return 0.0
    h, w = rgb_frame.shape[0], rgb_frame.shape[1]
    frame_area = max(1, h * w)
    score = 0.0
    for (_x, _y, fw, fh) in boxes:
        coverage = (fw * fh) / frame_area
        if coverage >= 0.08:
            score += 120
        elif coverage >= 0.03:
            score += 70
        else:
            score += 40
    return min(200.0, score)


@lru_cache(maxsize=1)
def is_available() -> bool:
    """For /health and dashboards: tells whether the boost is actually live."""
    cv2, _ = _try_import_cv2()
    return cv2 is not None
