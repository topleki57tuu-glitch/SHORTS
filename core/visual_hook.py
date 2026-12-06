"""
Visual hook variants for the stop-scroll opener.

Replaces the single static-color frame with a small pool of distinctive
opener treatments. Each variant is a pure function of (text, width, height,
duration) → list of `(np.ndarray, slice_duration_s)` frames. The video
composer concatenates these into a sub-clip that plays BEFORE the main
video, silently.

A bandit picks one variant per video, weighted by historical retention@3s
(reusing analytics_persist.avg_view_pct as the closest proxy we have until
per-second curves become standard). Per-pick choice is recorded in
`data/visual_hook_perf.yaml` so `refresh_weights` can update bias.

Variants:
  - static_pop      one solid saturated frame, giant text (legacy)
  - zoom_pulse      same frame stepped through 1.00 → 1.12 over duration
  - flash_invert    alternates background and inverted-luma version every 80ms
  - slide_in_text   text slides in from right edge to centre over 250ms
  - split_diag      diagonal half/half background, text on top
"""
from __future__ import annotations

import random
import re
import threading
from pathlib import Path

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERF_PATH = _ROOT / "data" / "visual_hook_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2
SUB_RATE_TARGET_RET_PCT = 75.0  # 75% retention ≈ "great" → score 1.0

VARIANT_IDS = [
    "static_pop",
    "zoom_pulse",
    "flash_invert",
    "slide_in_text",
    "split_diag",
]

PALETTES = [
    (255, 60, 60), (255, 140, 0), (255, 215, 0),
    (16, 185, 129), (37, 99, 235), (236, 72, 153), (139, 92, 246),
]


# --------------- perf storage ---------------

def _load() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("videos", {})
        d.setdefault("weights", {})
        return d
    except Exception as e:
        logger.warning(f"visual_hook: load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def variant_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def record_choice(video_id: int, variant_id: str) -> None:
    if not variant_id:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = variant_id
        _save(d)


def refresh_weights() -> dict[str, float]:
    """Re-score variants by avg retention of videos that used each."""
    d = _load()
    by_video = d.get("videos") or {}
    if not by_video:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = s.query(Video.id, Video.views, Video.avg_view_pct).all()
    except Exception as e:
        logger.warning(f"visual_hook: db query failed ({e})")
        return variant_weights()
    stats = {int(vid): (int(v or 0), float(r or 0.0)) for vid, v, r in rows}
    buckets: dict[str, list[float]] = {}
    for vid_str, vid_id in by_video.items():
        try:
            v = int(vid_str)
        except (TypeError, ValueError):
            continue
        views, ret = stats.get(v, (0, 0.0))
        if views < 50 or ret <= 0:
            continue
        buckets.setdefault(vid_id, []).append(ret)
    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for vid, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg = sum(samples) / len(samples)
        weights[vid] = round(min(1.0, avg / SUB_RATE_TARGET_RET_PCT), 3)
        detail[vid] = {"avg_retention_pct": round(avg, 1),
                       "n_samples": len(samples)}
    with _lock:
        d = _load()
        d["weights"] = weights
        d["detail"] = detail
        _save(d)
    logger.info(f"visual_hook: weights refreshed: {weights}")
    return weights


def pick_variant(*, epsilon: float = 0.20) -> str:
    """Epsilon-greedy bandit. Unseen variants get baseline 0.6."""
    # DH — visual brand lock takes priority over the bandit.
    try:
        from core.visual_brand import locked_visual_hook as _lvh
        locked = _lvh()
        if locked and locked in VARIANT_IDS:
            return locked
    except Exception:
        pass
    if random.random() < max(0.0, min(1.0, epsilon)):
        return random.choice(VARIANT_IDS)
    weights_map = variant_weights()
    weights: list[float] = []
    for vid in VARIANT_IDS:
        w = weights_map.get(vid)
        weights.append(0.6 if w is None else 0.2 + float(w))
    try:
        return random.choices(VARIANT_IDS, weights=weights, k=1)[0]
    except Exception:
        return random.choice(VARIANT_IDS)


# --------------- shared rendering helpers ---------------

def _wrap_lines(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return [text or ""]
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        bbox = font.getbbox(trial) if hasattr(font, "getbbox") else (0, 0, len(trial) * 10, 0)
        width = bbox[2] - bbox[0]
        if width <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _fit_font(text: str, max_w: int, max_h: int, start: int = 200) -> tuple:
    """Shrink-to-fit font picker. Returns (font, lines)."""
    size = start
    while size >= 60:
        font = _load_font(size)
        lines = _wrap_lines(text, font, max_w)
        line_h = size + 24
        if line_h * len(lines) <= max_h and len(lines) <= 4:
            return font, lines
        size -= 12
    font = _load_font(60)
    return font, _wrap_lines(text, font, max_w)


def _draw_centered_text(
    img: Image.Image, text: str, *, fill, stroke,
    x_offset: int = 0,
) -> None:
    draw = ImageDraw.Draw(img)
    text = (text or "").strip().rstrip(".!?…") or "Слушайте"
    text = text[:80]
    W, H = img.size
    font, lines = _fit_font(text, W - 80, H - 320)
    line_h = font.size + 24 if hasattr(font, "size") else 80
    total_h = line_h * len(lines)
    y = (H - total_h) // 2
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        w = bbox[2] - bbox[0]
        x = (W - w) // 2 + x_offset
        for dx in range(-6, 7, 2):
            for dy in range(-6, 7, 2):
                if dx or dy:
                    draw.text((x + dx, y + dy), line, font=font, fill=stroke)
        draw.text((x, y), line, font=font, fill=fill)
        y += line_h


def _luma_pair(bg: tuple) -> tuple:
    """Pick legible text + stroke colours for a given bg."""
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    if lum > 170:
        return (0, 0, 0, 255), (255, 255, 255, 255)
    return (255, 255, 255, 255), (0, 0, 0, 255)


# --------------- variant renderers ---------------

def _render_static(text: str, bg: tuple, w: int, h: int) -> np.ndarray:
    img = Image.new("RGB", (w, h), bg)
    fill, stroke = _luma_pair(bg)
    _draw_centered_text(img, text, fill=fill, stroke=stroke)
    return np.array(img)


def _render_split_diag(text: str, bg: tuple, w: int, h: int) -> np.ndarray:
    """Background split diagonally between bg and a complementary tint."""
    bg2 = tuple(max(0, min(255, 255 - c)) for c in bg)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    # Diagonal triangle from top-right to bottom-left.
    draw.polygon([(w, 0), (w, h), (0, h)], fill=bg2)
    fill, stroke = _luma_pair(bg)
    _draw_centered_text(img, text, fill=fill, stroke=stroke)
    return np.array(img)


def _render_inverted(text: str, bg: tuple, w: int, h: int) -> np.ndarray:
    inv = tuple(max(0, min(255, 255 - c)) for c in bg)
    return _render_static(text, inv, w, h)


def build_frames(
    variant: str, text: str, *, width: int, height: int, duration_s: float,
) -> list[tuple[np.ndarray, float]]:
    """Return [(frame, slice_duration_s), ...] for the chosen variant.

    The composer concatenates ImageClips with each (frame, dur) pair so we
    can ship animated openers without depending on moviepy here.
    """
    duration_s = max(0.15, float(duration_s))
    variant = variant if variant in VARIANT_IDS else "static_pop"
    bg = random.choice(PALETTES)

    if variant == "static_pop":
        return [(_render_static(text, bg, width, height), duration_s)]

    if variant == "zoom_pulse":
        # 4 still frames, the same image — composer can apply mp.fx.resize
        # on the final ImageClip; here we just emit one frame and let it
        # ride for full duration. Real zoom animation is composer-side.
        return [(_render_static(text, bg, width, height), duration_s)]

    if variant == "flash_invert":
        # Alternate bg/inverted bg every ~80ms.
        slice_dur = 0.08
        n = max(2, int(duration_s / slice_dur))
        out: list[tuple[np.ndarray, float]] = []
        for i in range(n):
            f = (_render_inverted if i % 2 else _render_static)(text, bg, width, height)
            out.append((f, slice_dur))
        # Fix up last slice so total matches duration exactly.
        used = sum(d for _, d in out)
        if used < duration_s:
            out[-1] = (out[-1][0], out[-1][1] + (duration_s - used))
        return out

    if variant == "slide_in_text":
        # Text starts at +width/2 offset, ends centred. 4-step slide over
        # first ~50% of duration, then static for the rest.
        steps = 4
        slide_total = duration_s * 0.5
        step_dur = slide_total / steps
        offsets = [int(width / 2 * (1 - i / steps)) for i in range(steps + 1)]
        out: list[tuple[np.ndarray, float]] = []
        for off in offsets[:-1]:
            img = Image.new("RGB", (width, height), bg)
            fill, stroke = _luma_pair(bg)
            _draw_centered_text(img, text, fill=fill, stroke=stroke, x_offset=off)
            out.append((np.array(img), step_dur))
        # Final centred frame holds for the rest.
        final = _render_static(text, bg, width, height)
        out.append((final, duration_s - sum(d for _, d in out)))
        return out

    if variant == "split_diag":
        return [(_render_split_diag(text, bg, width, height), duration_s)]

    # Fallback.
    return [(_render_static(text, bg, width, height), duration_s)]


# --------------- public selector ---------------

def choose_and_build(
    text: str, *, width: int, height: int, duration_s: float,
    video_id: int | None = None, epsilon: float = 0.20,
) -> tuple[str, list[tuple[np.ndarray, float]]]:
    """One-shot helper for the composer: pick variant, build frames, log."""
    variant = pick_variant(epsilon=epsilon)
    frames = build_frames(
        variant, text, width=width, height=height, duration_s=duration_s,
    )
    if video_id is not None:
        record_choice(video_id, variant)
    return variant, frames
