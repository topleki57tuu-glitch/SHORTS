"""
Question-mark sting overlays.

When the narrator asks a question (a sentence in the script ends with
``?``), we pop a large stylised question mark in the upper-third for
~0.6s, landing on the LAST word of that question. It reinforces the
beat of the question and pulls the eye to a deliberate visual anchor —
proven to lift retention right before the payoff sentence.

Limits: at most ``MAX_PER_VIDEO`` stings (default 2), with a min-gap
to keep the screen from feeling busy when several questions stack.

Pure-PIL renderer + caller-provided ``ImageClip`` factory so the
module imports cleanly without moviepy installed.
"""
from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.logger import logger


DEFAULT_DUR_S = 0.55
DEFAULT_MAX_PER_VIDEO = 2
DEFAULT_MIN_GAP_S = 3.0


# --------------- detection ---------------

# Sentence terminator detector — we want the END of every "?" sentence.
# Russian and English sentences both use the same character.
_QUESTION_END_RE = re.compile(r"[^?.!\n]+\?+")


def find_question_endings(script: str) -> list[str]:
    """Return the LAST word of every '?'-sentence (in script order).

    "Что это значит? И почему важно?" → ["значит", "важно"]
    """
    if not script:
        return []
    out: list[str] = []
    for m in _QUESTION_END_RE.finditer(script):
        sent = m.group(0).rstrip("?").strip()
        if not sent:
            continue
        # Last whitespace-delimited token. Apostrophes/dashes can sit
        # INSIDE a word ("What's", "co-op") but trailing/leading ones
        # ('quoted') get stripped so the matched token is just the word.
        tokens = re.findall(r"[\w'-]+", sent, flags=re.UNICODE)
        tokens = [t.strip("'-") for t in tokens if t.strip("'-")]
        if tokens:
            out.append(tokens[-1])
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^\w]", "", (s or "").lower(), flags=re.UNICODE)


def match_words_to_questions(
    last_words: list[str], words: list[dict],
) -> list[float]:
    """For each question-ending word find its FIRST matching timestamp
    in ``words`` (skipping already-claimed positions).

    Returns times in script order. Word indices already consumed are
    not re-used so two identical end-words ("важно", "важно") map to
    DIFFERENT timestamps, not the same one.
    """
    if not last_words or not words:
        return []
    consumed: set[int] = set()
    out: list[float] = []
    for qw in last_words:
        nq = _norm(qw)
        if not nq:
            continue
        # Scan forward for the first unconsumed word matching this stem.
        for i, w in enumerate(words):
            if i in consumed:
                continue
            nw = _norm(w.get("word", ""))
            if not nw:
                continue
            # Prefix match is forgiving for Russian morphology.
            if nw == nq or nw.startswith(nq) or nq.startswith(nw):
                try:
                    out.append(float(w.get("start", 0.0)))
                except Exception:
                    continue
                consumed.add(i)
                break
    return out


# --------------- rendering ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_sting_frame(
    *, width: int, height: int, scale: float = 1.0,
) -> np.ndarray:
    """Full-screen RGBA frame with a giant yellow ``?`` in the
    upper-third, positioned to NOT conflict with hook (already gone by
    then) and karaoke captions (live at the bottom).
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    base = int(height * 0.22)
    size = max(72, int(base * scale))
    font = _load_font(size)

    glyph = "?"
    bbox = draw.textbbox((0, 0), glyph, font=font)
    gw = bbox[2] - bbox[0]
    gh = bbox[3] - bbox[1]
    cx = (width - gw) // 2 - bbox[0]
    cy = int(height * 0.32) - gh // 2 - bbox[1]

    # Soft drop shadow.
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.text((cx + 8, cy + 12), glyph, font=font, fill=(0, 0, 0, 220))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(7)))

    # Heavy black stroke for legibility on any b-roll.
    for dx in range(-6, 7, 2):
        for dy in range(-6, 7, 2):
            if dx or dy:
                draw.text((cx + dx, cy + dy), glyph, font=font, fill=(0, 0, 0, 255))
    # Yellow body — same accent colour the hook & number-callout use.
    draw.text((cx, cy), glyph, font=font, fill=(255, 232, 0, 255))
    return np.array(img)


# --------------- public API ---------------

def build_overlays(
    *,
    ImageClip,
    script: str | None,
    words: list[dict] | None,
    width: int,
    height: int,
    duration_s: float,
    sting_dur_s: float = DEFAULT_DUR_S,
    max_per_video: int = DEFAULT_MAX_PER_VIDEO,
    min_gap_s: float = DEFAULT_MIN_GAP_S,
    skip_windows: list[tuple[float, float]] | None = None,
):
    """Return moviepy ImageClips for each detected question sting.

    Returns ``[]`` when:
      - No words/script, OR
      - No '?' sentences in the script, OR
      - All candidates fall inside ``skip_windows``.
    """
    if not script or not words or duration_s <= 0:
        return []
    endings = find_question_endings(script)
    if not endings:
        return []
    times = match_words_to_questions(endings, words)
    if not times:
        return []
    skip = list(skip_windows or [])

    placed: list[float] = []
    for t in times:
        if t < 0 or t >= duration_s - sting_dur_s - 0.05:
            continue
        sting_end = t + sting_dur_s
        if any(sting_end > s and t < e for s, e in skip):
            continue
        if placed and (t - placed[-1]) < min_gap_s:
            continue
        placed.append(t)
        if len(placed) >= max_per_video:
            break

    if not placed:
        return []

    clips = []
    for t in placed:
        d = min(sting_dur_s, max(0.20, duration_s - t - 0.05))
        try:
            big = render_sting_frame(width=width, height=height, scale=1.35)
            clip = ImageClip(big).set_start(t).set_duration(d)
            # Scale-in pop: 1.35 → 1.0 over the first 35% of the sting.
            try:
                from moviepy.video.fx.resize import resize as _resize
                clip = clip.fx(
                    _resize,
                    lambda u, full=d: max(
                        0.85,
                        1.35 - 0.50 * min(1.0, u / max(0.001, full * 0.35)),
                    ),
                )
            except Exception:
                pass
            try:
                clip = clip.crossfadein(0.06).crossfadeout(0.18)
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"question_sting: clip build failed at t={t} ({e})")

    if clips:
        logger.info(
            f"question_sting: placed {len(clips)} stings at "
            + ", ".join(f"{t:.2f}s" for t in placed[:len(clips)])
        )
    return clips


__all__ = [
    "find_question_endings",
    "match_words_to_questions",
    "render_sting_frame",
    "build_overlays",
]
