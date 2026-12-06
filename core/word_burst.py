"""
Word-burst overlay (DC).

Karaoke subtitles already lift+colour the active word. DC stacks a
**bigger** visual burst on the **emphasis** subset: 130-150% scale +
hot colour + micro-shake for ~120ms at word onset. The eye locks on
the moving token → can't drift away.

Produces an additive overlay layer; doesn't replace the existing
karaoke pill. ~3-8 bursts per video (only on numbers, ALL-CAPS,
"никогда / только / впервые / nobody / never").
"""
from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


DEFAULT_BURST_DUR_S = 0.42
BURST_SCALE = 1.4
MAX_BURSTS_PER_VIDEO = 10


# Stems that signal high-emphasis tokens. Calibrated so each one is
# RARE in everyday Russian/English narration. The original list
# included plain ``"все"`` which matched ``все`` / ``всё`` / ``всех``
# in completely neutral sentences (``все люди``, ``всех касается``)
# and over-fired bursts. The all-caps form ``ВСЕ`` still triggers via
# the separate ALL-CAPS rule, so we don't lose the genuinely emphatic
# uses — just the noisy lowercase ones.
_EMPHASIS_STEMS = (
    "никогда", "всегда", "только", "впервые", "именно",
    "забудь", "забудьте", "теперь", "сразу", "никто",
    "everyone", "never", "always", "only", "finally", "nobody",
)
_BURST_COLOR = (255, 230, 0, 255)
_BURST_STROKE = (220, 30, 30, 255)


def is_burst_word(word: str) -> bool:
    """Same shape as the legacy _is_emphasis heuristic but tuned tighter:
    only the rarest / most-visceral tokens fire bursts."""
    if not word:
        return False
    w = word.strip().rstrip(".,!?;:»\"'")
    if not w:
        return False
    # Numbers + percentages always burst (MrBeast-style).
    if any(ch.isdigit() for ch in w):
        return True
    letters = [c for c in w if c.isalpha()]
    if len(letters) >= 3 and all(c == c.upper() for c in letters):
        return True
    wl = w.lower()
    if any(wl.startswith(s) for s in _EMPHASIS_STEMS):
        return True
    return False


def _load_font(size: int):
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_burst_frame(*, word: str, width: int, height: int,
                       size: int = 220) -> np.ndarray:
    """Big bold token rendered centered-ish on transparent canvas."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = (word or "").strip().rstrip(".,!?;:»\"'")[:24]
    # Shrink-to-fit.
    cur = size
    font = _load_font(cur)
    while cur > 70:
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= width - 80:
            break
        cur -= 12
        font = _load_font(cur)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (width - tw) // 2
    y = int(height * 0.40)
    # Thick red outline, yellow fill (matches existing emphasis palette).
    for dx in range(-6, 7, 2):
        for dy in range(-6, 7, 2):
            if dx or dy:
                draw.text((x + dx, y + dy), text, font=font, fill=_BURST_STROKE)
    draw.text((x, y), text, font=font, fill=_BURST_COLOR)
    return np.array(img)


def pick_burst_words(
    words: list[dict], *,
    max_n: int = MAX_BURSTS_PER_VIDEO,
    min_gap_s: float = 1.5,
    skip_windows: list[tuple[float, float]] | None = None,
    burst_dur: float = DEFAULT_BURST_DUR_S,
    exclude_numbers: bool = False,
) -> list[dict]:
    """From a TTS word list, return the subset that should fire bursts.

    ``skip_windows`` is an optional list of ``(start, end)`` tuples in
    seconds during which bursts must NOT fire (e.g. the hook overlay
    window at the start, or the staggered outro window at the end).
    Bursts whose visible duration would *overlap* one of these windows
    are silently skipped — saves rendering work and prevents the
    half-clipped-animation pop the audit caught at video_67.

    ``burst_dur`` is the on-screen duration of a single burst; we use
    it to project where the burst would end and reject candidates
    whose tail falls inside a skip window.

    ``exclude_numbers`` skips digit-bearing tokens (``87%``, ``2017``,
    ``3x``) when set. Use this when the more elaborate
    :mod:`core.number_callout` overlay is also active — otherwise
    both would fire on the same word and stack into a 1.4×+1.6×
    double-pop that the audit flagged as visually noisy.
    """
    if not words:
        return []
    skip = list(skip_windows or [])
    out: list[dict] = []
    last_t = -10.0
    for w in words:
        text = w.get("word", "")
        if not is_burst_word(text):
            continue
        if exclude_numbers and any(ch.isdigit() for ch in (text or "")):
            continue
        try:
            start = float(w.get("start", 0.0))
        except (TypeError, ValueError):
            continue
        if start - last_t < min_gap_s:
            continue
        burst_end = start + burst_dur
        # Reject if any part of the burst lands inside a skip window.
        if any(burst_end > s and start < e for s, e in skip):
            continue
        out.append(w)
        last_t = start
        if len(out) >= max_n:
            break
    return out


def build_overlays(*, ImageClip, words: list[dict] | None,
                   width: int, height: int, duration_s: float,
                   burst_dur: float = DEFAULT_BURST_DUR_S,
                   scale: float = BURST_SCALE):
    """Return a list of moviepy overlays for word-bursts."""
    chosen = pick_burst_words(words or [])
    if not chosen:
        return []
    clips = []
    for w in chosen:
        try:
            start = float(w.get("start", 0.0))
        except (TypeError, ValueError):
            continue
        if start >= duration_s - 0.1:
            continue
        d = min(burst_dur, max(0.18, duration_s - start - 0.05))
        try:
            frame = render_burst_frame(
                word=w.get("word", ""),
                width=width, height=height, size=220,
            )
            clip = ImageClip(frame).set_start(start).set_duration(d)
            # Pop animation: scale 1→`scale`→1 within first 0.18s.
            try:
                import moviepy.video.fx.all as vfx
                clip = clip.fx(
                    vfx.resize,
                    lambda t: 1.0 + (scale - 1.0)
                    * max(0.0, 1.0 - abs(t - 0.09) / 0.09)
                    if t < 0.18 else 1.0,
                )
            except Exception:
                pass
            # Fade-out the burst so it doesn't compete with karaoke after.
            try:
                clip = clip.crossfadeout(min(0.18, d * 0.5))
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"word_burst: build failed for '{w.get('word')}' ({e})")
    if clips:
        logger.info(
            f"word_burst: placed {len(clips)} bursts "
            f"({[w.get('word') for w in chosen]})"
        )
    return clips
