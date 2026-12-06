"""
Typewriter-style animated code clip renderer.

Generates an MP4 that progressively reveals a code snippet line by line
on a Carbon-style background, with a blinking cursor at the active edit
position. Used as a deterministic, API-free B-roll fallback for scenes
whose stock-search keyword is too abstract for Pexels (``enumerate
function example``, ``list comprehension demo``, etc.) — instead of
shipping unrelated "snake & waterfall" footage we ship the exact code
the narrator is talking about.

Render pipeline:
  1. Build a reveal schedule — a list of (n_chars_revealed, cursor_on)
     tuples, one per output frame.
  2. For each schedule step, ask ``core.code_render.render_code_card``
     for the partial code's PIL image, paste it onto a 1080×1920 RGB
     frame at the same position the static cards use, and convert to
     a numpy array.
  3. Hand the frame list to imageio_ffmpeg to encode as MP4 with a
     fast preset — typical 5-second clip lands in ~1.5s.

Tested for offline determinism (no network, no LLM, no clock).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from core.code_render import render_code_card
from core.logger import logger


# ---- defaults ----

DEFAULT_FPS = 8                  # plenty for a typewriter feel
DEFAULT_BG = (15, 17, 22)        # near-black; matches Carbon body bottom
LINE_REVEAL_S = 0.55             # how long it takes to reveal one line
CURSOR_BLINK_HZ = 2              # cursor toggles 2× per second
DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
CARD_WIDTH_FRACTION = 0.85       # card occupies ~85% of frame width


# ---- schedule ----

def compute_reveal_schedule(
    code: str,
    *,
    duration_s: float,
    fps: int = DEFAULT_FPS,
    line_reveal_s: float = LINE_REVEAL_S,
) -> list[tuple[int, bool]]:
    """Return ``[(n_chars_revealed, cursor_on)]`` for every output frame.

    Reveal logic:
      - Each line takes ``line_reveal_s`` seconds.
      - After all lines are visible, the rest of ``duration_s`` is a
        static hold of the full code.
      - The cursor blinks at ``CURSOR_BLINK_HZ`` throughout.
      - When the schedule's reveal time exceeds the requested duration
        we still emit a final full-code frame so the clip never ends
        on a half-typed snippet.
    """
    if not code:
        return []
    n_frames = max(1, int(round(duration_s * fps)))
    lines = code.split("\n")
    cum_chars: list[int] = []
    n = 0
    for ln in lines:
        n += len(ln)
        cum_chars.append(n)
        n += 1  # the "\n" itself counts toward the reveal cursor

    schedule: list[tuple[int, bool]] = []
    blink_period_frames = max(1, fps // (2 * CURSOR_BLINK_HZ))
    for f in range(n_frames):
        t = f / max(1, fps)
        # Which line is currently being revealed?
        line_idx = min(len(lines) - 1, int(t / line_reveal_s))
        # 0..1 within the current line.
        within = (t - line_idx * line_reveal_s) / max(0.001, line_reveal_s)
        within = max(0.0, min(1.0, within))
        # Chars revealed = full prior lines + (within × current line len).
        prior = cum_chars[line_idx - 1] + 1 if line_idx > 0 else 0
        cur_len = len(lines[line_idx])
        revealed = prior + int(round(cur_len * within))
        revealed = min(revealed, len(code))
        # If we've passed the last line, hold full code.
        if line_idx >= len(lines) - 1 and within >= 1.0:
            revealed = len(code)
        cursor_on = (f // blink_period_frames) % 2 == 0
        schedule.append((revealed, cursor_on))
    # Force the last frame to show the complete code so freeze-frame
    # thumbnails don't catch a half-typed line.
    if schedule:
        schedule[-1] = (len(code), schedule[-1][1])
    return schedule


# ---- frame rendering ----

def _compose_frame(
    code_partial: str,
    *,
    lang: str,
    cursor_on: bool,
    width: int,
    height: int,
    bg: tuple[int, int, int],
) -> np.ndarray:
    """Render one frame as an RGB numpy array sized ``width × height``."""
    display = code_partial + ("|" if cursor_on else " ")
    card_w = int(width * CARD_WIDTH_FRACTION)
    card = render_code_card(display, lang=lang, width=card_w)

    bg_img = Image.new("RGB", (width, height), bg)
    if card.size != (1, 1):
        x = (width - card.size[0]) // 2
        y = (height - card.size[1]) // 2
        # PIL paste with alpha mask preserves transparency edges of the
        # card's drop shadow.
        bg_img.paste(card, (x, y), card if card.mode == "RGBA" else None)
    return np.array(bg_img, dtype=np.uint8)


def render_frames(
    code: str,
    *,
    lang: str,
    schedule: list[tuple[int, bool]],
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    bg: tuple[int, int, int] = DEFAULT_BG,
) -> list[np.ndarray]:
    """Render each frame in ``schedule`` to a numpy RGB array.

    Frame caching: most consecutive frames have the same ``(revealed,
    cursor_on)`` tuple (cursor blinks slower than the reveal advances),
    so we memoise on that key — turns ~40 PIL renders for a 5s clip
    into ~12 unique renders, cutting wall-clock by ~70%.
    """
    if not code or not schedule:
        return []
    cache: dict[tuple[int, bool], np.ndarray] = {}
    out: list[np.ndarray] = []
    for revealed, cursor_on in schedule:
        key = (revealed, cursor_on)
        frame = cache.get(key)
        if frame is None:
            frame = _compose_frame(
                code[:revealed],
                lang=lang,
                cursor_on=cursor_on,
                width=width,
                height=height,
                bg=bg,
            )
            cache[key] = frame
        out.append(frame)
    return out


# ---- mp4 writer ----

def make_typewriter_mp4(
    code: str,
    *,
    out_path: str | Path,
    lang: str = "python",
    duration_s: float = 5.0,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
) -> Path:
    """Encode a typewriter-style clip and return the written file path.

    Uses imageio_ffmpeg directly — bypasses moviepy's heavy clip-graph
    machinery for a 50-100% speedup on short clips.
    """
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    schedule = compute_reveal_schedule(code, duration_s=duration_s, fps=fps)
    frames = render_frames(code, lang=lang, schedule=schedule, width=width, height=height)
    if not frames:
        raise RuntimeError("typewriter: no frames produced for empty code")

    # Encode via imageio's ffmpeg writer — installed transitively as a
    # dep of moviepy, so it's already on disk.
    import imageio.v2 as iio  # noqa: PLC0415  — lazy import
    with iio.get_writer(
        str(p),
        fps=fps,
        codec="libx264",
        quality=8,
        macro_block_size=1,  # allow non-mod-16 sizes (we hand 1080×1920)
        ffmpeg_log_level="error",
    ) as w:
        for fr in frames:
            w.append_data(fr)
    logger.info(
        f"code_animation: wrote {p.name} "
        f"({len(frames)} frames @ {fps}fps, {duration_s:.1f}s, {width}×{height})"
    )
    return p


__all__ = [
    "compute_reveal_schedule",
    "render_frames",
    "make_typewriter_mp4",
    "DEFAULT_FPS",
    "DEFAULT_WIDTH",
    "DEFAULT_HEIGHT",
]
