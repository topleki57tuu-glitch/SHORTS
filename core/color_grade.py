"""
Per-series / per-topic color grading.

Each video gets a deterministic palette derived from `series_id` (preferred)
or a topic-category fingerprint, applied to the B-roll layer as a fast
numpy LUT. Viewers begin to recognise serie at a glance: "the cold-blue
crypto videos", "the amber dev-fail videos".

Implementation: pure NumPy. Three knobs per palette:
  - tint:        per-channel multiplier (R, G, B) ≈ [0.7..1.2]
  - gamma:       global gamma curve (~0.9..1.15) for contrast feel
  - saturation:  scale around per-pixel luma (~0.85..1.25)

Applied via moviepy's `clip.fl_image(grade_fn)` in the composer.
"""
from __future__ import annotations

import hashlib
import re
from typing import Iterable

import numpy as np


# Curated palettes. Each handled by a stable id; new palettes can be appended
# without disturbing series-id → palette mappings (we hash deterministically).
PALETTES: dict[str, dict] = {
    "neutral": {
        "tint": (1.00, 1.00, 1.00),
        "gamma": 1.00,
        "saturation": 1.00,
    },
    "warm_amber": {
        # Bias toward warm orange/red; crushes blues a bit. "Dev-fails / personal".
        "tint": (1.10, 1.00, 0.85),
        "gamma": 0.96,
        "saturation": 1.10,
    },
    "cool_blue": {
        # Crypto / fintech / cyber feel.
        "tint": (0.88, 0.96, 1.18),
        "gamma": 1.02,
        "saturation": 0.95,
    },
    "neon_purple": {
        # AI/ML/futurism.
        "tint": (1.05, 0.86, 1.18),
        "gamma": 0.98,
        "saturation": 1.18,
    },
    "emerald": {
        # Productivity / how-tos / wins.
        "tint": (0.92, 1.10, 0.96),
        "gamma": 1.00,
        "saturation": 1.05,
    },
    "magenta_pop": {
        # Gossip / entertainment / drama.
        "tint": (1.15, 0.92, 1.05),
        "gamma": 0.97,
        "saturation": 1.20,
    },
    "monochrome_steel": {
        # History / serious / archival.
        "tint": (0.96, 0.98, 1.05),
        "gamma": 1.05,
        "saturation": 0.55,
    },
}

# Topic-keyword routing. First match wins.
KEYWORD_TO_PALETTE: list[tuple[tuple[str, ...], str]] = [
    (("crypto", "крипт", "блокчейн", "биткоин", "fintech", "финанс"), "cool_blue"),
    (("ai", "ml", "нейросет", "gpt", "llm", "искусствен"), "neon_purple"),
    (("python", "javascript", "rust", "go ", "разработ", "программ", "code", "dev"), "warm_amber"),
    (("трюк", "лайфхак", "продуктив", "быстрее", "оптимизац", "успех"), "emerald"),
    (("история", "ретро", "архив", "1980", "1990"), "monochrome_steel"),
    (("драма", "сканд", "разоблач", "слух"), "magenta_pop"),
]


def palette_for(*, series_id: str | None = None, topic: str | None = None) -> tuple[str, dict]:
    """Return (palette_id, palette_dict) for this video.

    Priority:
      1. If `series_id` is set → hash it deterministically into the palette pool.
         Same series always gets the same look.
      2. Else if `topic` matches a keyword bucket → use that palette.
      3. Else → "neutral" (no grading applied).
    """
    if series_id:
        sid = str(series_id)
        digest = hashlib.sha1(sid.encode("utf-8")).digest()
        ids = [k for k in PALETTES.keys() if k != "neutral"]
        if ids:
            chosen = ids[digest[0] % len(ids)]
            return chosen, PALETTES[chosen]
    if topic:
        low = topic.lower()
        for keywords, pid in KEYWORD_TO_PALETTE:
            if any(kw in low for kw in keywords):
                return pid, PALETTES.get(pid, PALETTES["neutral"])
    return "neutral", PALETTES["neutral"]


# --------------- frame transform ---------------

def _build_gamma_lut(gamma: float) -> np.ndarray:
    """256-entry uint8 gamma LUT."""
    g = max(0.5, min(2.0, float(gamma)))
    xs = np.arange(256, dtype=np.float32) / 255.0
    ys = np.power(xs, 1.0 / g) * 255.0
    return np.clip(ys, 0, 255).astype(np.uint8)


def _apply_saturation(frame: np.ndarray, sat: float) -> np.ndarray:
    """Saturation around per-pixel luma. sat=1 → no-op."""
    if abs(sat - 1.0) < 1e-3:
        return frame
    f = frame.astype(np.float32)
    luma = (0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2])[..., None]
    out = luma + (f - luma) * sat
    return np.clip(out, 0, 255).astype(np.uint8)


def grade_frame(frame: np.ndarray, palette: dict) -> np.ndarray:
    """Apply palette tint + gamma + saturation to a single RGB frame.

    Designed to be called via `clip.fl_image(...)` so it must be fast.
    Operates in-place where it can.
    """
    if frame is None:
        return frame
    if frame.ndim != 3 or frame.shape[2] < 3:
        return frame
    tint = palette.get("tint", (1.0, 1.0, 1.0))
    gamma = float(palette.get("gamma", 1.0))
    sat = float(palette.get("saturation", 1.0))

    rgb = frame[..., :3].astype(np.float32)
    rgb[..., 0] *= float(tint[0])
    rgb[..., 1] *= float(tint[1])
    rgb[..., 2] *= float(tint[2])
    np.clip(rgb, 0, 255, out=rgb)
    out = rgb.astype(np.uint8)

    if abs(gamma - 1.0) > 1e-3:
        lut = _build_gamma_lut(gamma)
        out = lut[out]

    out = _apply_saturation(out, sat)
    if frame.shape[2] == 4:
        # Preserve alpha untouched.
        return np.dstack([out, frame[..., 3]])
    return out


def make_grader(palette: dict):
    """Return a frame-fn closure usable with `clip.fl_image`."""
    p = dict(palette or {})
    return lambda f: grade_frame(f, p)
