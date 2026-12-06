"""
Stat-card reveal.

Picks the single most-impactful number in the script ("87%", "3.2x",
"$1.2B", "200ms") and reveals it as a big centred card. The number
**ticks from 0 → target** over ~0.4s with an ease-out cubic curve,
then holds for ~1.0s, then fades.

Headliner moment, NOT sprinkling — at most ONE per video. Co-exists
with ``number_callout`` (small upper-third pop on every detected
number) by emitting an ``occupied`` time window so the composer can
suppress the same digit being callout-popped at the same instant.

Pure PIL renderer + caller-provided clip factories so the module
imports cleanly without moviepy installed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.logger import logger


# Total card lifetime: 0.4s ramp + 1.0s hold + 0.2s fade-out (handled by caller).
DEFAULT_TICK_DUR_S = 0.40
DEFAULT_HOLD_DUR_S = 1.00
DEFAULT_FADE_DUR_S = 0.20

# Match the same number tokens as ``core.number_callout`` so we can
# reliably advertise occupied windows back to it.
_NUMBER_RE = re.compile(
    r"""
    (?<![\w])(
        \$\s?\d+(?:[\.,]\d+)?\s?[KMBkmb]?\b
      | \d+(?:[\.,]\d+)?\s?%
      | \d+(?:[\.,]\d+)?\s?[xх]\b
      | \d+(?:[\.,]\d+)?\s?(?:ms|MS|с|s)\b
      | \d{2,}(?:[\.,]\d{3})*(?:[\.,]\d+)?
    )(?![\w])
    """,
    re.VERBOSE | re.UNICODE,
)


# --------------- data model ---------------

@dataclass(frozen=True)
class Headliner:
    """Chosen 'main stat' for the video.

    ``start_t``     — when the narrator says it (Whisper timestamp)
    ``target``      — numeric value to tick TO (e.g. 87.0, 3.2)
    ``unit``        — suffix to keep static during the tick ("%", "x",
                       "ms", "K", "M", "B", "$" prefix gets re-rendered)
    ``prefix``      — typically "$" or "" (rendered to the LEFT)
    ``is_integer``  — controls digit formatting during the tick
    ``token``       — the original text token ("87%", "$1.2B") — used so
                       ``number_callout`` can skip the same one.
    """
    start_t: float
    target: float
    unit: str
    prefix: str
    is_integer: bool
    token: str


# --------------- parsing ---------------

def _parse_token(token: str) -> tuple[float, str, str, bool] | None:
    """Return ``(target_value, unit_suffix, prefix, is_integer)`` for a
    detected number token, or ``None`` if it can't be parsed."""
    if not token:
        return None
    t = token.strip().replace(" ", "")
    prefix = ""
    if t.startswith("$"):
        prefix = "$"
        t = t[1:]
    # Unit detection (longest match wins so "ms" beats "s").
    unit = ""
    for u in ("ms", "MS", "%", "x", "х", "K", "M", "B", "k", "m", "b", "с", "s"):
        if t.endswith(u):
            unit = u.upper() if u in ("k", "m", "b", "ms") else u
            t = t[: -len(u)]
            break
    # Normalise comma decimal.
    t = t.replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d+)?", t):
        return None
    try:
        val = float(t)
    except ValueError:
        return None
    is_int = "." not in t
    return (val, unit, prefix, is_int)


# --------------- selection ---------------

def _norm_word(w: str) -> str:
    return re.sub(r"[^\w%$.]", "", (w or "").lower(), flags=re.UNICODE)


def _match_to_word(token: str, words: list[dict]) -> int | None:
    digits = re.sub(r"[^\d]", "", token)
    if not digits or not words:
        return None
    for i, w in enumerate(words):
        nw = _norm_word(w.get("word", ""))
        nw_digits = re.sub(r"[^\d]", "", nw)
        if nw_digits and digits in nw_digits:
            return i
    return None


def _score_token(parsed: tuple[float, str, str, bool]) -> int:
    """Higher score = more "headliner-y". Used to rank candidates so we
    pick THE impressive number (87%, $1.2B) over a coordinate-style
    number (page 2017).
    """
    val, unit, prefix, _ = parsed
    score = 0
    if unit in ("%", "X", "Х", "x", "х"):
        score += 10
    if unit in ("K", "M", "B"):
        score += 8
    if prefix == "$":
        score += 6
    if val >= 100:
        score += 3
    elif val >= 10:
        score += 1
    return score


def find_headliner(
    script: str,
    words: list[dict],
    *,
    duration_s: float,
    skip_windows: Iterable[tuple[float, float]] | None = None,
    card_dur_s: float = DEFAULT_TICK_DUR_S + DEFAULT_HOLD_DUR_S + DEFAULT_FADE_DUR_S,
) -> Headliner | None:
    """Pick the single most-impactful stat in ``script`` that:
      - parses cleanly,
      - can be aligned to a Whisper word, and
      - lands outside every ``skip_windows`` zone (hook, outro stack).
    """
    if not script or not words or duration_s <= 0:
        return None
    skip = list(skip_windows or [])
    best: tuple[int, Headliner] | None = None
    for m in _NUMBER_RE.finditer(script):
        token = m.group(1).strip()
        parsed = _parse_token(token)
        if parsed is None:
            continue
        idx = _match_to_word(token, words)
        if idx is None:
            continue
        try:
            t = float(words[idx].get("start", 0.0))
        except Exception:
            continue
        if t < 0 or t + card_dur_s > duration_s - 0.05:
            continue
        # The HOLD portion of the card lasts longer than a flash; we
        # check the whole window vs skip zones.
        if any(t + card_dur_s > s and t < e for s, e in skip):
            continue
        score = _score_token(parsed)
        if best is None or score > best[0]:
            val, unit, prefix, is_int = parsed
            best = (score, Headliner(
                start_t=t, target=val, unit=unit, prefix=prefix,
                is_integer=is_int, token=token,
            ))
    return best[1] if best else None


# --------------- rendering ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _format_tick(value: float, *, is_integer: bool) -> str:
    """Format the currently-ticking value as a clean string."""
    if is_integer:
        return str(int(round(value)))
    # One decimal for floats so 3.2 stays readable as it ticks.
    s = f"{value:.1f}"
    # Trim trailing zero ONLY at the very end of the tick (target reached)
    # so "3.0" doesn't appear mid-animation.
    return s


def render_stat_frame(
    value_str: str,
    *,
    unit: str,
    prefix: str,
    width: int,
    height: int,
    scale: float = 1.0,
) -> np.ndarray:
    """Render the stat card as a transparent full-screen RGBA frame.

    Card lives centred horizontally, anchored at roughly the upper-third
    so it doesn't fight the karaoke band at the bottom.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Glassy dark panel behind the number so it pops over bright b-roll.
    panel_h = int(height * 0.34)
    panel_w = int(width * 0.86)
    px = (width - panel_w) // 2
    py = int(height * 0.18)

    # Drop shadow.
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    try:
        sdraw.rounded_rectangle(
            [px + 6, py + 10, px + panel_w + 6, py + panel_h + 10],
            radius=40, fill=(0, 0, 0, 170),
        )
    except AttributeError:
        sdraw.rectangle(
            [px + 6, py + 10, px + panel_w + 6, py + panel_h + 10], fill=(0, 0, 0, 170),
        )
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(12)))

    draw = ImageDraw.Draw(img)
    try:
        draw.rounded_rectangle(
            [px, py, px + panel_w, py + panel_h],
            radius=40, fill=(12, 14, 30, 235),
            outline=(255, 232, 0, 255), width=5,
        )
    except AttributeError:
        draw.rectangle([px, py, px + panel_w, py + panel_h], fill=(12, 14, 30, 235))

    # ---- Number ----
    base_size = int(height * 0.16)
    num_size = max(56, int(base_size * scale))
    num_font = _load_font(num_size)
    num_text = f"{prefix}{value_str}"
    nb = draw.textbbox((0, 0), num_text, font=num_font)
    nw = nb[2] - nb[0]
    nh = nb[3] - nb[1]
    nx = (width - nw) // 2 - nb[0]
    ny = py + (panel_h - nh) // 2 - int(panel_h * 0.05) - nb[1]
    # Heavy stroke for legibility on any b-roll.
    for dx in (-4, 0, 4):
        for dy in (-4, 0, 4):
            if dx or dy:
                draw.text((nx + dx, ny + dy), num_text, font=num_font, fill=(0, 0, 0, 255))
    draw.text((nx, ny), num_text, font=num_font, fill=(255, 232, 0, 255))

    # ---- Unit pill (only when unit present) ----
    if unit:
        unit_size = max(28, int(num_size * 0.45))
        ufont = _load_font(unit_size)
        ub = draw.textbbox((0, 0), unit, font=ufont)
        uw = ub[2] - ub[0]
        uh = ub[3] - ub[1]
        ux = (width - uw) // 2 - ub[0]
        uy = ny + nh + 20
        for dx in (-2, 0, 2):
            for dy in (-2, 0, 2):
                if dx or dy:
                    draw.text((ux + dx, uy + dy), unit, font=ufont, fill=(0, 0, 0, 255))
        draw.text((ux, uy), unit, font=ufont, fill=(255, 255, 255, 255))

    return np.array(img)


# --------------- public API ---------------

def _ease_out_cubic(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return 1.0 - (1.0 - p) ** 3


def build_overlays(
    *,
    ImageClip,
    VideoClip=None,
    words: list[dict] | None,
    script: str | None,
    width: int,
    height: int,
    duration_s: float,
    tick_dur_s: float = DEFAULT_TICK_DUR_S,
    hold_dur_s: float = DEFAULT_HOLD_DUR_S,
    fade_dur_s: float = DEFAULT_FADE_DUR_S,
    skip_windows: list[tuple[float, float]] | None = None,
):
    """Return ``(clips, occupied)``.

    ``clips``      — list of moviepy clips ready to layer onto the
                     composite. Empty list when no headliner survives.
    ``occupied``   — list of ``(start, end)`` windows the stat-card
                     is reserving. Callers must add these to the
                     overlay skip-window set BEFORE running
                     ``number_callout`` so the same digit doesn't get
                     double-popped.
    """
    if not words or not script or duration_s <= 0:
        return [], []
    head = find_headliner(
        script, words,
        duration_s=duration_s,
        skip_windows=skip_windows,
        card_dur_s=tick_dur_s + hold_dur_s + fade_dur_s,
    )
    if head is None:
        return [], []

    total = tick_dur_s + hold_dur_s
    occupied = [(head.start_t, head.start_t + total + fade_dur_s)]

    # Lazy moviepy import — only needed when we actually have a clip.
    if VideoClip is None:
        try:
            from moviepy.video.VideoClip import VideoClip as _VC
            VideoClip = _VC
        except Exception as e:
            logger.debug(f"stat_card: VideoClip unavailable ({e}); falling back to static")

    if VideoClip is not None:
        def _make_rgb(t: float, head=head, tick=tick_dur_s):
            if t < tick:
                p = _ease_out_cubic(t / tick)
                cur = head.target * p
            else:
                cur = head.target
            val_str = _format_tick(cur, is_integer=head.is_integer)
            frame = render_stat_frame(
                val_str, unit=head.unit, prefix=head.prefix,
                width=width, height=height,
            )
            return frame[..., :3]

        def _make_mask(t: float, head=head, tick=tick_dur_s):
            if t < tick:
                p = _ease_out_cubic(t / tick)
                cur = head.target * p
            else:
                cur = head.target
            val_str = _format_tick(cur, is_integer=head.is_integer)
            frame = render_stat_frame(
                val_str, unit=head.unit, prefix=head.prefix,
                width=width, height=height,
            )
            return frame[..., 3].astype("float32") / 255.0

        try:
            rgb = VideoClip(_make_rgb, duration=total).set_start(head.start_t)
            mask = VideoClip(_make_mask, duration=total, ismask=True).set_start(head.start_t)
            rgb = rgb.set_mask(mask)
            try:
                rgb = rgb.crossfadein(0.10).crossfadeout(fade_dur_s)
            except Exception:
                pass
            logger.info(
                f"stat_card: headliner={head.prefix}{head.target}{head.unit} "
                f"at t={head.start_t:.2f}s"
            )
            return [rgb], occupied
        except Exception as e:
            logger.warning(f"stat_card: VideoClip build failed ({e}); using static ImageClip")

    # Fallback: a single static ImageClip at the target value (no tick).
    val_str = _format_tick(head.target, is_integer=head.is_integer)
    frame = render_stat_frame(
        val_str, unit=head.unit, prefix=head.prefix,
        width=width, height=height,
    )
    try:
        clip = (
            ImageClip(frame)
            .set_start(head.start_t)
            .set_duration(total)
        )
        try:
            clip = clip.crossfadein(0.10).crossfadeout(fade_dur_s)
        except Exception:
            pass
        return [clip], occupied
    except Exception as e:
        logger.warning(f"stat_card: ImageClip fallback failed ({e})")
        return [], []


__all__ = [
    "Headliner",
    "find_headliner",
    "render_stat_frame",
    "build_overlays",
]
