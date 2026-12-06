"""
Keyword-synced cutaway (DE).

Instead of swapping the full B-roll on every keyword (expensive — costs
Pexels fetches), we paint a brief **white-frame + caption card** for
~0.25s exactly at word onset for the highest-value keywords:
proper nouns, numbers, brand names, contrarian markers.

Effect: the eye gets a "stamp of confirmation" of what it just heard.
Cheap (pure PIL), works on top of the existing karaoke layer, and
synced to word-level timestamps which we already have.

Lighter sibling of `word_burst` (DC):
  - DC pops the word VISUALLY (big yellow text)
  - DE pops the SCREEN (full-bleed flash + word card)
We rate-limit so they don't fire on the same word.
"""
from __future__ import annotations

import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


DEFAULT_CUTAWAY_S = 0.22
MAX_CUTAWAYS = 5
MIN_GAP_S = 2.5

# Capitalised word that isn't a sentence start = likely proper noun.
# Allows mixed-case mid-word (OpenAI, iPhone, GraphQL) by matching any
# letters after the leading capital.
_PROPER_RE = re.compile(r"[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё]{2,}", re.UNICODE)
_NUMERIC_RE = re.compile(r"\d")


def _load_font(size: int):
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def is_cutaway_word(word: str, *, is_first_in_sentence: bool = False) -> bool:
    if not word:
        return False
    w = word.strip().rstrip(".,!?;:»\"'")
    if not w:
        return False
    if _NUMERIC_RE.search(w):
        return True
    if not is_first_in_sentence and _PROPER_RE.fullmatch(w):
        return True
    return False


def render_cutaway_frame(*, word: str, width: int, height: int) -> np.ndarray:
    """White flash background with a chunky black caption box."""
    img = Image.new("RGBA", (width, height), (255, 255, 255, 215))
    draw = ImageDraw.Draw(img)
    text = word.strip().rstrip(".,!?;:»\"'")[:24].upper()
    size = 240
    font = _load_font(size)
    while size > 90:
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= width - 100:
            break
        size -= 16
        font = _load_font(size)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad = 36
    box_w = tw + pad * 2
    box_h = th + pad * 2
    x = (width - box_w) // 2
    y = int(height * 0.40)
    try:
        draw.rounded_rectangle(
            (x, y, x + box_w, y + box_h),
            radius=24, fill=(0, 0, 0, 245),
        )
    except AttributeError:
        draw.rectangle((x, y, x + box_w, y + box_h), fill=(0, 0, 0, 245))
    draw.text((x + pad, y + pad - 6), text, font=font, fill=(255, 230, 0, 255))
    return np.array(img)


def pick_cutaway_words(words: list[dict], *, max_n: int = MAX_CUTAWAYS,
                       min_gap_s: float = MIN_GAP_S,
                       skip_starts: set[float] | None = None) -> list[dict]:
    """Choose word entries that get a cutaway flash."""
    if not words:
        return []
    skip_starts = skip_starts or set()
    out: list[dict] = []
    last_t = -10.0
    # First word of a script is usually the hook (a proper noun often IS
    # the hook), so don't treat position 0 as sentence-start.
    prev_word_end_sentence = False
    for w in words:
        text = w.get("word", "") or ""
        try:
            start = float(w.get("start", 0.0))
        except (TypeError, ValueError):
            continue
        if any(abs(start - s) < 0.15 for s in skip_starts):
            prev_word_end_sentence = bool(re.search(r"[.!?]$", text))
            continue
        if is_cutaway_word(text, is_first_in_sentence=prev_word_end_sentence):
            if start - last_t >= min_gap_s:
                out.append(w)
                last_t = start
                if len(out) >= max_n:
                    break
        prev_word_end_sentence = bool(re.search(r"[.!?]$", text))
    return out


def build_overlays(*, ImageClip, words: list[dict] | None,
                   width: int, height: int, duration_s: float,
                   skip_starts: set[float] | None = None,
                   cutaway_dur: float = DEFAULT_CUTAWAY_S):
    """Return moviepy ImageClip overlays for keyword cutaways.

    `skip_starts`: a set of word-start timestamps to avoid (typically the
    word_burst picks) so DE and DC never fire on the same word.
    """
    chosen = pick_cutaway_words(words or [], skip_starts=skip_starts)
    if not chosen:
        return []
    clips = []
    for w in chosen:
        try:
            start = float(w.get("start", 0.0))
        except (TypeError, ValueError):
            continue
        if start >= duration_s - 0.15:
            continue
        d = min(cutaway_dur, max(0.10, duration_s - start - 0.05))
        try:
            frame = render_cutaway_frame(
                word=w.get("word", ""),
                width=width, height=height,
            )
            clip = ImageClip(frame).set_start(start).set_duration(d)
            try:
                clip = clip.crossfadein(0.04).crossfadeout(0.10)
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"keyword_cutaway: build failed ({e})")
    if clips:
        logger.info(
            f"keyword_cutaway: placed {len(clips)} flashes "
            f"({[w.get('word') for w in chosen]})"
        )
    return clips
