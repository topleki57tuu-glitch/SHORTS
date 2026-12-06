"""
Hand-drawn doodle annotations.

Detects "attention cues" in the script ("обрати внимание", "вот тут",
"посмотри сюда", "именно", "запомни") and draws an animated red doodle
around the screen at those word-timestamps. Three primitive shapes —
circle, arrow, underline — picked at random per cue.

The doodle is rendered with a tiny per-segment jitter (~2-3px) so it
reads as hand-drawn rather than CAD-perfect. Each cue produces 4 frames
showing draw progression (0.25 → 0.5 → 0.75 → 1.0 of the path), each
held for ~0.08s, then a static hold for the remaining duration.

Falls back silently on missing word timings or no cue match.
"""
from __future__ import annotations

import math
import random
import re
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw

from core.logger import logger


CUE_PATTERNS = [
    r"обрати\s+вниман",
    r"посмотри\s+сюда",
    r"посмотрите\s+сюда",
    r"вот\s+тут",
    r"именно\s+здесь",
    r"запомни",
    r"запомните",
    r"смотри\s+внимательн",
    r"look\s+here",
    r"watch\s+this",
    r"pay\s+attention",
]
_CUE_RE = re.compile("|".join(CUE_PATTERNS), re.IGNORECASE | re.UNICODE)
MAX_DOODLES = 3
DOODLE_DURATION_S = 1.2
DRAW_REVEAL_S = 0.32         # how long the "drawing in" animation lasts
DOODLE_COLOR = (235, 52, 52, 255)  # red
DOODLE_STROKE = 6
JITTER_PX = 2


# --------------- cue detection ---------------

def find_cue_seconds(
    script: str, words: list[dict], *, max_cues: int = MAX_DOODLES,
) -> list[float]:
    """Return up to max_cues timestamps where attention cues are spoken."""
    if not script or not words:
        return []
    matches = list(_CUE_RE.finditer(script))
    if not matches:
        return []
    flat_text = ""
    word_starts: list[float] = []
    char_to_idx: list[int] = []
    for i, w in enumerate(words):
        token = (w.get("word") or "").strip()
        if not token:
            continue
        if flat_text:
            flat_text += " "
            char_to_idx.append(-1)
        for _ in token:
            char_to_idx.append(i)
        flat_text += token
        try:
            word_starts.append(float(w.get("start", 0.0)))
        except Exception:
            word_starts.append(0.0)
    flat_low = flat_text.lower()
    seconds: list[float] = []
    used: set[int] = set()
    for m in matches:
        # Find this phrase in `flat_text` (case-insensitive).
        needle = m.group(0).lower()
        idx = flat_low.find(needle)
        if idx < 0:
            continue
        # First word index covered.
        word_idx = char_to_idx[idx] if idx < len(char_to_idx) else -1
        if word_idx < 0 or word_idx in used:
            continue
        used.add(word_idx)
        if word_idx < len(words):
            try:
                t = float(words[word_idx].get("start", 0.0))
            except Exception:
                continue
            seconds.append(round(t, 2))
        if len(seconds) >= max_cues:
            break
    return sorted(set(seconds))[:max_cues]


# --------------- doodle rendering ---------------

def _jitter(x: float, y: float) -> tuple[int, int]:
    return (int(x + random.uniform(-JITTER_PX, JITTER_PX)),
            int(y + random.uniform(-JITTER_PX, JITTER_PX)))


def render_doodle_frame(
    *, kind: str, width: int, height: int, progress: float,
    cx: int | None = None, cy: int | None = None,
    radius: int | None = None, seed: int = 0,
) -> np.ndarray:
    """Return an RGBA frame with the doodle drawn at `progress` ∈ [0..1]."""
    progress = max(0.0, min(1.0, float(progress)))
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    rng = random.Random(seed or 1)
    cx = cx if cx is not None else width // 2
    cy = cy if cy is not None else int(height * 0.42)
    r = radius if radius is not None else min(width, height) // 4

    if progress <= 1e-6:
        return np.array(img)

    if kind == "circle":
        steps = max(4, int(96 * progress))
        prev_x = prev_y = None
        for i in range(steps + 1):
            ang = -math.pi / 2 + (2 * math.pi) * (i / 96.0)
            x = cx + r * math.cos(ang)
            y = cy + r * math.sin(ang)
            jx, jy = (x + rng.uniform(-JITTER_PX, JITTER_PX),
                      y + rng.uniform(-JITTER_PX, JITTER_PX))
            if prev_x is not None:
                draw.line(
                    (prev_x, prev_y, jx, jy),
                    fill=DOODLE_COLOR, width=DOODLE_STROKE,
                )
            prev_x, prev_y = jx, jy
    elif kind == "arrow":
        # Diagonal arrow ending at (cx, cy), incoming from upper-right.
        end_x, end_y = cx, cy
        start_x = cx + r
        start_y = cy - int(r * 0.7)
        # Animate shaft progress.
        sx = start_x + (end_x - start_x) * progress
        sy = start_y + (end_y - start_y) * progress
        draw.line(
            (start_x, start_y, sx + rng.uniform(-JITTER_PX, JITTER_PX),
             sy + rng.uniform(-JITTER_PX, JITTER_PX)),
            fill=DOODLE_COLOR, width=DOODLE_STROKE,
        )
        if progress > 0.7:
            # Arrowhead.
            ah_len = 22
            angle = math.atan2(end_y - start_y, end_x - start_x)
            for off in (math.pi / 6, -math.pi / 6):
                hx = end_x - ah_len * math.cos(angle + off)
                hy = end_y - ah_len * math.sin(angle + off)
                draw.line(
                    (end_x, end_y, hx, hy),
                    fill=DOODLE_COLOR, width=DOODLE_STROKE,
                )
    elif kind == "underline":
        y_line = cy + r
        x0 = cx - r
        x1 = x0 + int(2 * r * progress)
        # Hand-drawn wavy underline: 6 short segments with jitter.
        n_seg = 8
        prev = None
        for i in range(n_seg + 1):
            xx = x0 + (x1 - x0) * (i / n_seg)
            yy = y_line + rng.uniform(-2, 2)
            cur = (xx, yy)
            if prev is not None:
                draw.line(
                    (prev[0], prev[1], cur[0], cur[1]),
                    fill=DOODLE_COLOR, width=DOODLE_STROKE,
                )
            prev = cur
    else:
        # Unknown kind → empty layer.
        pass
    return np.array(img)


# --------------- public API ---------------

def build_overlays(
    *, ImageClip, width: int, height: int, duration_s: float,
    script: str, words: list[dict] | None,
    cue_seconds: list[float] | None = None,
):
    """Build moviepy clips for each detected cue. Returns list of overlays."""
    seconds = list(cue_seconds) if cue_seconds is not None else find_cue_seconds(
        script or "", words or [], max_cues=MAX_DOODLES,
    )
    if not seconds:
        return []
    kinds = ("circle", "arrow", "underline")
    out = []
    for i, t in enumerate(seconds):
        kind = kinds[i % len(kinds)]
        seed = int(t * 1000) + i
        # Build 4 reveal frames + 1 hold frame.
        frame_durs = [DRAW_REVEAL_S / 4] * 4
        progresses = [0.25, 0.5, 0.75, 1.0]
        hold_dur = max(0.0, DOODLE_DURATION_S - DRAW_REVEAL_S)
        if hold_dur > 0:
            frame_durs.append(hold_dur)
            progresses.append(1.0)
        # Cap if too close to end.
        total = sum(frame_durs)
        if t + total > duration_s - 0.1:
            slack = max(0.2, duration_s - t - 0.1)
            scale = slack / max(total, 1e-3)
            frame_durs = [d * scale for d in frame_durs]
        for prog, dur in zip(progresses, frame_durs):
            try:
                frame = render_doodle_frame(
                    kind=kind, width=width, height=height,
                    progress=prog, seed=seed,
                )
                clip = ImageClip(frame).set_start(t).set_duration(dur)
                out.append(clip)
                t += dur
            except Exception as e:
                logger.debug(f"doodle: clip build failed ({e})")
                break
    if out:
        logger.info(f"doodle: placed {len(seconds)} cue(s) at {seconds}")
    return out
