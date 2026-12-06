"""
Interactive Quiz Cards — Curiosity Gap Activator.

When the script contains a ``quiz_pick`` hook formula (two-option
question), this module renders a polished card overlay:

  1. **Question phase** (3 s): Card with question text, options A and B,
     and a ticking circular countdown timer.
  2. **Reveal phase** (1.5 s): Correct option highlighted green (✓),
     wrong option faded red (✗). A brief SFX cue lands on the reveal.

The viewer is forced to make a mental choice and wait for the payoff,
dramatically boosting mid-video retention.

Architecture:
  - Pure-PIL renderer — no moviepy imports at module level.
  - ``build_quiz_overlay`` returns moviepy clip(s) via caller-provided
    ``ImageClip`` factory (same pattern as ``question_sting``).
  - Fail-soft: returns ``[]`` on any error.

Quiz data is extracted from the script through simple heuristics or
supplied directly by the hook generator.
"""
from __future__ import annotations

import math
import re
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import settings
from core.logger import logger


# ─── Defaults ────────────────────────────────────────────────────────────────

QUESTION_PHASE_S = 3.0
REVEAL_PHASE_S   = 1.5
TOTAL_DUR_S      = QUESTION_PHASE_S + REVEAL_PHASE_S

CARD_W = 920
CARD_H = 520
CARD_RADIUS = 36
CARD_Y_CENTER = 700        # vertical centre of card on 1920-high canvas

TIMER_RADIUS = 42
TIMER_CX = CARD_W - 80     # relative to card left
TIMER_CY = 70

# Colour palette (dark card with neon accents — premium look).
_BG         = (18, 18, 24, 235)         # near-black translucent
_BORDER     = (90, 90, 120, 200)        # subtle silver border
_TEXT_Q     = (255, 255, 255, 255)      # white question text
_TEXT_OPT   = (220, 220, 230, 255)      # light grey option text
_LABEL_A    = (120, 90, 255, 255)       # violet — option A badge
_LABEL_B    = (0, 200, 255, 255)        # cyan   — option B badge
_GREEN_OK   = (50, 220, 100, 255)       # correct answer highlight
_RED_WRONG  = (240, 60, 70, 200)        # wrong answer highlight
_TIMER_ARC  = (255, 232, 0, 255)        # yellow countdown arc
_TIMER_BG   = (50, 50, 60, 180)        # dimmed timer background


# ─── Font helpers ────────────────────────────────────────────────────────────

def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = (
        (["arialbd.ttf", "segoeui.ttf"] if bold else [])
        + ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"]
    )
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(text: str, font: ImageFont.ImageFont, max_w: int) -> list[str]:
    """Word-wrap ``text`` so no line exceeds ``max_w`` pixels."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        test = f"{cur} {w}".strip()
        bbox = font.getbbox(test)
        if (bbox[2] - bbox[0]) > max_w and cur:
            lines.append(cur)
            cur = w
        else:
            cur = test
    if cur:
        lines.append(cur)
    return lines or [text]


# ─── Quiz data extraction ───────────────────────────────────────────────────

_QUIZ_RE = re.compile(
    r"(?:quiz|вопрос|выбери|угадай)[^?]*\?"
    r".*?(?:A[.):]\s*(.+?))\s+"
    r"(?:B[.):]\s*(.+?))\s*(?:[?.!\n]|$)",
    re.IGNORECASE | re.DOTALL,
)


def extract_quiz(script: str) -> dict | None:
    """Try to pull a quiz block from the script.

    Returns ``{"question": ..., "a": ..., "b": ..., "correct": "a"|"b"}``
    or None if nothing found.

    The ``correct`` field defaults to ``"a"`` — can be overridden by the
    caller if the hook generator supplies richer data.
    """
    if not script:
        return None
    m = _QUIZ_RE.search(script)
    if not m:
        return None
    # Extract the question sentence before A/B options.
    full = m.group(0)
    q_end = full.find("A")
    question = full[:q_end].strip().rstrip("?").strip() + "?"
    return {
        "question": question,
        "a": m.group(1).strip(),
        "b": m.group(2).strip(),
        "correct": "a",
    }


# ─── Renderers ───────────────────────────────────────────────────────────────

def _draw_rounded_rect(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int, int, int],
    radius: int,
    fill=None,
    outline=None,
    width: int = 1,
):
    """Draw a rounded rectangle (PIL ≥ 9.2 has native, fallback for older)."""
    try:
        draw.rounded_rectangle(xy, radius=radius, fill=fill,
                               outline=outline, width=width)
    except AttributeError:
        draw.rectangle(xy, fill=fill, outline=outline, width=width)


def render_question_frame(
    *,
    question: str,
    option_a: str,
    option_b: str,
    timer_frac: float,       # 1.0 → 0.0 as countdown progresses
    canvas_w: int = 1080,
    canvas_h: int = 1920,
) -> np.ndarray:
    """Render the QUESTION phase card (before the answer is revealed)."""
    img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # Card background (centred horizontally).
    cx = (canvas_w - CARD_W) // 2
    cy = CARD_Y_CENTER - CARD_H // 2

    # Shadow layer.
    shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    _draw_rounded_rect(sd, (cx + 6, cy + 10, cx + CARD_W + 6, cy + CARD_H + 10),
                       CARD_RADIUS, fill=(0, 0, 0, 160))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(12)))

    draw = ImageDraw.Draw(img)
    _draw_rounded_rect(draw, (cx, cy, cx + CARD_W, cy + CARD_H),
                       CARD_RADIUS, fill=_BG, outline=_BORDER, width=2)

    # Question text.
    font_q = _load_font(38, bold=True)
    lines = _wrap(question, font_q, CARD_W - 120)
    ty = cy + 50
    for ln in lines[:3]:
        draw.text((cx + 50, ty), ln, font=font_q, fill=_TEXT_Q)
        ty += 48

    # Option badges.
    font_opt = _load_font(32)
    opt_y = cy + CARD_H - 200

    # Option A
    _draw_rounded_rect(draw, (cx + 50, opt_y, cx + CARD_W // 2 - 20, opt_y + 80),
                       18, fill=(40, 30, 80, 200), outline=_LABEL_A, width=2)
    draw.text((cx + 70, opt_y + 6), "A", font=_load_font(28, True), fill=_LABEL_A)
    a_lines = _wrap(option_a, font_opt, CARD_W // 2 - 150)
    draw.text((cx + 108, opt_y + 24), a_lines[0], font=font_opt, fill=_TEXT_OPT)

    # Option B
    bx = cx + CARD_W // 2 + 20
    _draw_rounded_rect(draw, (bx, opt_y, cx + CARD_W - 50, opt_y + 80),
                       18, fill=(10, 40, 60, 200), outline=_LABEL_B, width=2)
    draw.text((bx + 20, opt_y + 6), "B", font=_load_font(28, True), fill=_LABEL_B)
    b_lines = _wrap(option_b, font_opt, CARD_W // 2 - 150)
    draw.text((bx + 58, opt_y + 24), b_lines[0], font=font_opt, fill=_TEXT_OPT)

    # Circular countdown timer (top-right of card).
    tcx = cx + TIMER_CX
    tcy = cy + TIMER_CY
    r = TIMER_RADIUS
    draw.ellipse([tcx - r, tcy - r, tcx + r, tcy + r], fill=_TIMER_BG)
    if timer_frac > 0:
        arc_end = 90 - int(360 * timer_frac)
        arc_start = 90
        draw.arc([tcx - r + 4, tcy - r + 4, tcx + r - 4, tcy + r - 4],
                 start=arc_end, end=arc_start, fill=_TIMER_ARC, width=5)
    # Timer digits.
    remaining = max(0, int(math.ceil(timer_frac * QUESTION_PHASE_S)))
    draw.text((tcx - 10, tcy - 16), str(remaining),
              font=_load_font(30, True), fill=_TIMER_ARC)

    return np.array(img)


def render_reveal_frame(
    *,
    question: str,
    option_a: str,
    option_b: str,
    correct: str,            # "a" or "b"
    canvas_w: int = 1080,
    canvas_h: int = 1920,
) -> np.ndarray:
    """Render the REVEAL phase card (correct answer highlighted)."""
    img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    cx = (canvas_w - CARD_W) // 2
    cy = CARD_Y_CENTER - CARD_H // 2

    # Shadow.
    shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    _draw_rounded_rect(sd, (cx + 6, cy + 10, cx + CARD_W + 6, cy + CARD_H + 10),
                       CARD_RADIUS, fill=(0, 0, 0, 160))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(12)))

    draw = ImageDraw.Draw(img)
    _draw_rounded_rect(draw, (cx, cy, cx + CARD_W, cy + CARD_H),
                       CARD_RADIUS, fill=_BG, outline=_BORDER, width=2)

    # Question text.
    font_q = _load_font(38, bold=True)
    lines = _wrap(question, font_q, CARD_W - 120)
    ty = cy + 50
    for ln in lines[:3]:
        draw.text((cx + 50, ty), ln, font=font_q, fill=_TEXT_Q)
        ty += 48

    font_opt = _load_font(32)
    opt_y = cy + CARD_H - 200

    a_ok = correct == "a"
    b_ok = correct == "b"

    # Option A (highlight green if correct, else red-dim).
    a_fill = (30, 80, 40, 230) if a_ok else (80, 20, 20, 150)
    a_border = _GREEN_OK if a_ok else _RED_WRONG
    _draw_rounded_rect(draw, (cx + 50, opt_y, cx + CARD_W // 2 - 20, opt_y + 80),
                       18, fill=a_fill, outline=a_border, width=3)
    mark_a = "✓" if a_ok else "✗"
    draw.text((cx + 60, opt_y + 6), mark_a, font=_load_font(28, True), fill=a_border)
    a_lines = _wrap(option_a, font_opt, CARD_W // 2 - 150)
    draw.text((cx + 100, opt_y + 24), a_lines[0], font=font_opt, fill=_TEXT_OPT)

    # Option B.
    bx = cx + CARD_W // 2 + 20
    b_fill = (30, 80, 40, 230) if b_ok else (80, 20, 20, 150)
    b_border = _GREEN_OK if b_ok else _RED_WRONG
    _draw_rounded_rect(draw, (bx, opt_y, cx + CARD_W - 50, opt_y + 80),
                       18, fill=b_fill, outline=b_border, width=3)
    mark_b = "✓" if b_ok else "✗"
    draw.text((bx + 10, opt_y + 6), mark_b, font=_load_font(28, True), fill=b_border)
    b_lines = _wrap(option_b, font_opt, CARD_W // 2 - 150)
    draw.text((bx + 50, opt_y + 24), b_lines[0], font=font_opt, fill=_TEXT_OPT)

    return np.array(img)


# ─── Public API ──────────────────────────────────────────────────────────────

def build_quiz_overlay(
    *,
    ImageClip,
    script: str | None,
    words: list[dict] | None,
    width: int = 1080,
    height: int = 1920,
    duration_s: float,
    quiz_data: dict | None = None,
    quiz_start_s: float | None = None,
):
    """Build quiz card overlay clips.

    Parameters
    ----------
    ImageClip : moviepy.editor.ImageClip
        Passed from the caller so this module stays import-light.
    script : str
        Full script text (used for extraction if quiz_data is None).
    words : list[dict]
        Word-timestamp dicts from TTS.
    width, height : int
        Canvas dimensions.
    duration_s : float
        Total video duration.
    quiz_data : dict, optional
        Pre-extracted quiz ``{"question", "a", "b", "correct"}``.
        If None, tries ``extract_quiz(script)``.
    quiz_start_s : float, optional
        Override for when the quiz should appear. Defaults to 35% of
        total duration (mid-video sweet spot).

    Returns
    -------
    list : moviepy ImageClip overlays (empty on error / no quiz found).
    """
    # Gate owned by ``video_composer`` via ``overlay_bandits.pick``;
    # helper stays callable for ad-hoc preview / regression tests.

    qd = quiz_data or extract_quiz(script or "")
    if not qd:
        logger.debug("quiz_card: no quiz data found in script, skipping")
        return []

    question = qd["question"]
    opt_a = qd["a"]
    opt_b = qd["b"]
    correct = qd.get("correct", "a")

    # Determine start time.
    t0 = quiz_start_s
    if t0 is None:
        t0 = round(duration_s * 0.35, 2)
    # Ensure the card fits within the video.
    if t0 + TOTAL_DUR_S > duration_s:
        t0 = max(0.0, duration_s - TOTAL_DUR_S - 0.1)

    clips = []
    fps = 12  # low fps is fine for a mostly-static card with a timer

    try:
        # ── Question phase (animated countdown timer) ────────────────────
        from moviepy.editor import VideoClip
        import functools

        @functools.lru_cache(maxsize=32)
        def _rgba_for_q(t):
            frac = max(0.0, 1.0 - t / QUESTION_PHASE_S)
            return render_question_frame(
                question=question, option_a=opt_a, option_b=opt_b,
                timer_frac=frac, canvas_w=width, canvas_h=height,
            )

        def make_q_frame_rgb(t):
            return _rgba_for_q(t)[:, :, :3]

        def make_q_frame_mask(t):
            return _rgba_for_q(t)[:, :, 3].astype("float32") / 255.0

        q_mask_clip = VideoClip(make_q_frame_mask, ismask=True, duration=QUESTION_PHASE_S)
        q_clip = (
            VideoClip(make_q_frame_rgb, duration=QUESTION_PHASE_S)
            .set_fps(fps)
            .set_mask(q_mask_clip)
            .set_start(t0)
        )
        try:
            q_clip = q_clip.crossfadein(0.15)
        except Exception:
            pass
        clips.append(q_clip)

        # ── Reveal phase (static frame) ──────────────────────────────────
        reveal = render_reveal_frame(
            question=question, option_a=opt_a, option_b=opt_b,
            correct=correct, canvas_w=width, canvas_h=height,
        )
        reveal_rgb = reveal[:, :, :3]
        reveal_mask = reveal[:, :, 3].astype("float32") / 255.0
        r_mask_clip = ImageClip(reveal_mask, ismask=True)
        r_clip = (
            ImageClip(reveal_rgb)
            .set_mask(r_mask_clip)
            .set_start(t0 + QUESTION_PHASE_S)
            .set_duration(REVEAL_PHASE_S)
        )
        try:
            r_clip = r_clip.crossfadeout(0.2)
        except Exception:
            pass
        clips.append(r_clip)

        logger.info(
            f"quiz_card: placed quiz at {t0:.1f}s "
            f"(question {QUESTION_PHASE_S}s + reveal {REVEAL_PHASE_S}s)"
        )

    except Exception as e:
        logger.error(f"quiz_card: overlay build failed ({e})")
        return []

    return clips


__all__ = [
    "extract_quiz",
    "render_question_frame",
    "render_reveal_frame",
    "build_quiz_overlay",
]
