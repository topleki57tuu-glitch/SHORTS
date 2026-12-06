"""
Animated number callouts.

Numbers in the script ("87%", "2017", "$1.2B", "3 ошибки") are the highest-
retention anchors a viewer can see. We detect them with a small regex
arsenal, match each detected number to its TTS timestamp via word-level
timings, and render a giant bouncing-text overlay at that exact second.

The callout is on screen for ~0.6s with a quick scale-in (1.4 → 1.0) so it
reads as a punctuating beat rather than a static caption.

All numpy frame work is testable; moviepy clip creation lives behind a
caller-provided `ImageClip` factory so the module imports cleanly without
moviepy in unit tests.
"""
from __future__ import annotations

import re
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


# Regex catches: percentages, currency amounts, big counts, years, ratios.
_NUMBER_RE = re.compile(
    r"""
    (?<![\w])(
        \$\s?\d+(?:[\.,]\d+)?\s?[KMBkmb]?\b
      | \d+(?:[\.,]\d+)?\s?%
      | \d+(?:[\.,]\d+)?\s?[xх]\b
      | \d{2,}(?:[\.,]\d{3})*(?:[\.,]\d+)?
      | \d+\s?(?:из|of)\s?\d+
    )(?![\w])
    """,
    re.VERBOSE | re.UNICODE,
)
MAX_CALLOUTS = 4
DEFAULT_DURATION = 0.6
MIN_GAP_S = 1.5    # don't double-pop two numbers within 1.5s


# --------------- detection ---------------

def find_numbers(text: str) -> list[str]:
    """Return distinct number tokens (preserving order of first appearance)."""
    if not text:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for m in _NUMBER_RE.finditer(text):
        token = m.group(1).strip()
        norm = re.sub(r"\s+", "", token).lower()
        if norm in seen:
            continue
        seen.add(norm)
        out.append(token)
    return out


def _norm_word(w: str) -> str:
    return re.sub(r"[^\w%$]", "", (w or "").lower(), flags=re.UNICODE)


def match_number_to_word(token: str, words: list[dict]) -> int | None:
    """Find the index in `words` whose normalised text contains the digit
    sequence of `token`. Returns None if not found.
    """
    if not token or not words:
        return None
    digits = re.sub(r"[^\d]", "", token)
    if not digits:
        return None
    for i, w in enumerate(words):
        nw = _norm_word(w.get("word", ""))
        if not nw:
            continue
        nw_digits = re.sub(r"[^\d]", "", nw)
        if nw_digits and digits in nw_digits:
            return i
    return None


# --------------- rendering ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_callout_frame(
    token: str, *, width: int, height: int, scale: float = 1.0,
) -> np.ndarray:
    """Render a transparent RGBA frame with `token` rendered HUGE near
    upper-third of the screen.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    base = max(96, height // 9)
    size = max(56, int(base * scale))
    font = _load_font(size)
    bbox = draw.textbbox((0, 0), token, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = (width - tw) // 2
    y = int(height * 0.18) - th // 2
    # Heavy black stroke for legibility on any B-roll.
    for dx in range(-7, 8, 2):
        for dy in range(-7, 8, 2):
            if dx or dy:
                draw.text((x + dx, y + dy), token, font=font, fill=(0, 0, 0, 255))
    # Saturated yellow body — same accent colour as the hook overlay.
    draw.text((x, y), token, font=font, fill=(255, 235, 0, 255))
    return np.array(img)


# --------------- public API ---------------

def build_overlays(
    *, ImageClip, script: str, words: list[dict] | None,
    width: int, height: int, duration_s: float,
    callout_dur_s: float = DEFAULT_DURATION,
    skip_windows: list[tuple[float, float]] | None = None,
):
    """Return moviepy ImageClips for each detected & timed number callout.

    ``skip_windows`` is an optional list of ``(start, end)`` tuples in
    seconds during which callouts must NOT fire (hook overlay window,
    staggered outro slots). Callouts that would visibly overlap any of
    these are silently dropped — saves render compute and prevents the
    number-pop animation from being clipped mid-flight by the outro
    card.

    Returns [] when there are no numbers, no word timings, or the timeline
    is too short for a callout to land cleanly.
    """
    if not script or not words or duration_s <= 0:
        return []
    tokens = find_numbers(script)
    if not tokens:
        return []
    skip = list(skip_windows or [])
    placements: list[tuple[float, str]] = []
    for tok in tokens:
        idx = match_number_to_word(tok, words)
        if idx is None:
            continue
        try:
            t = float(words[idx].get("start", 0.0))
        except Exception:
            continue
        if t >= duration_s - 0.4:
            continue
        # Drop callouts whose visible window crosses a skip zone.
        callout_end = t + callout_dur_s
        if any(callout_end > s and t < e for s, e in skip):
            continue
        # Drop calls too close to a previously placed callout.
        if placements and (t - placements[-1][0]) < MIN_GAP_S:
            continue
        placements.append((t, tok))
        if len(placements) >= MAX_CALLOUTS:
            break
    if not placements:
        return []

    clips = []
    for t, tok in placements:
        # Two-stage clip: a brief 1.4× scale "punch" then natural-size hold.
        d = min(callout_dur_s, max(0.25, duration_s - t - 0.2))
        try:
            big = render_callout_frame(tok, width=width, height=height, scale=1.4)
            clip = ImageClip(big).set_start(t).set_duration(d)
            try:
                from moviepy.video.fx.resize import resize as _resize
                clip = clip.fx(
                    _resize,
                    lambda u, full=d: max(0.85, 1.4 - 0.55 * min(1.0, u / max(0.001, full * 0.45))),
                )
            except Exception:
                pass
            try:
                clip = clip.crossfadein(0.06).crossfadeout(0.18)
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"number_callout: clip build failed at t={t} ({e})")
    if clips:
        logger.info(
            f"number_callout: placed {len(clips)} callouts: "
            + ", ".join(f"{t:.1f}s={tok}" for t, tok in placements[:len(clips)])
        )
    return clips
