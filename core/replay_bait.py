"""
Replay-bait outro overlay (CF).

In the last second of the Short we paint an explicit text overlay
prompting the viewer to replay ("Посмотри ещё раз — пропустил деталь").
Stacks with `loop_ending.py` (BE): BE makes the seam invisible, CF
gives the conscious viewer a reason to consciously rewatch.

Pure overlay — never mutates the bg, only adds an ImageClip on top of
the final 1.0s.
"""
from __future__ import annotations

import random

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


DEFAULT_OUTRO_DURATION_S = 1.0

MESSAGES_RU = (
    "Посмотри ещё раз — пропустил деталь",
    "Смотри второй раз — увидишь больше",
    "Кто заметил подвох? Пересмотри ↺",
    "Замени один кадр — поймёшь смысл",
    "Глянь снова — там есть подсказка",
)
MESSAGES_EN = (
    "Watch again — you missed a detail",
    "Replay it — there's a hidden bit",
    "Did you catch it? Replay ↺",
)

BG_COLOR = (0, 0, 0, 175)
TEXT_COLOR = (255, 230, 60, 255)


def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _is_russian(text: str) -> bool:
    sample = (text or "")[:200]
    cyr = sum(1 for ch in sample if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    return cyr >= max(2, len(sample) * 0.05)


def render_frame(*, text: str, width: int, height: int) -> np.ndarray:
    """Render a single RGBA frame with the replay-bait text card."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Choose size that fits the width.
    size = max(48, height // 22)
    while size >= 28:
        font = _load_font(size)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= width - 80:
            break
        size -= 4
    font = _load_font(size)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 36, 26
    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2
    x = (width - box_w) // 2
    y = int(height * 0.78)
    # Rounded-rect background.
    radius = min(28, box_h // 2)
    try:
        draw.rounded_rectangle(
            (x, y, x + box_w, y + box_h),
            radius=radius, fill=BG_COLOR,
        )
    except AttributeError:
        draw.rectangle((x, y, x + box_w, y + box_h), fill=BG_COLOR)
    # Text on top.
    draw.text(
        (x + pad_x, y + pad_y - 4),
        text, font=font, fill=TEXT_COLOR,
    )
    return np.array(img)


def build_overlay(
    *, ImageClip, width: int, height: int, duration_s: float,
    script: str = "", outro_dur: float = DEFAULT_OUTRO_DURATION_S,
    rng: random.Random | None = None,
):
    """Return an ImageClip for the last `outro_dur` seconds, or None."""
    if duration_s <= outro_dur + 0.3:
        return None
    pool = MESSAGES_RU if _is_russian(script or "") else MESSAGES_EN
    r = rng or random
    text = r.choice(pool)
    try:
        frame = render_frame(text=text, width=width, height=height)
        clip = (
            ImageClip(frame)
            .set_start(max(0.0, duration_s - outro_dur))
            .set_duration(outro_dur)
        )
        try:
            clip = clip.crossfadein(min(0.25, outro_dur * 0.5))
        except Exception:
            pass
        logger.info(f"replay_bait: outro '{text}' at last {outro_dur:.2f}s")
        return clip
    except Exception as e:
        logger.debug(f"replay_bait: clip build failed ({e})")
        return None
