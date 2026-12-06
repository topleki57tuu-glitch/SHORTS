"""
Generate 3 thumbnail variants for YouTube's Test & Compare (manual upload).

Variant A: same as the standard thumbnail (top banner, yellow text).
Variant B: bottom banner, magenta text, larger font.
Variant C: full-frame neon-magenta border + centered hook in white.

All saved to `output/thumbnails/<video_id>/{a,b,c}.jpg`. The pipeline still
uploads variant A as the primary thumbnail; the user can pick another in
YouTube Studio → Test & Compare.
"""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from config import settings
from core.logger import logger
from core.thumbnail import _hook_from_script, _score_frame, _wrap_lines, _load_font


W, H = 1080, 1920
MARGIN = 70
ACCENT_MAGENTA = (236, 72, 153)
ACCENT_CYAN = (34, 211, 238)
YELLOW = (255, 232, 0)


def _pick_best_frame(video_path: str, samples: int = 10) -> Image.Image:
    from moviepy.editor import VideoFileClip
    clip = VideoFileClip(video_path)
    try:
        dur = clip.duration or 1.0
        times = np.linspace(dur * 0.2, dur * 0.8, samples)
        best_score, best_frame = -1.0, None
        for t in times:
            try:
                f = clip.get_frame(float(t))
            except Exception:
                continue
            s = _score_frame(f.astype(np.float32))
            if s > best_score:
                best_score, best_frame = s, f
        if best_frame is None:
            best_frame = clip.get_frame(dur / 2)
        img = Image.fromarray(best_frame)
        if img.size != (W, H):
            img = img.resize((W, H), Image.LANCZOS)
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=110, threshold=3))
        return img.convert("RGB")
    finally:
        clip.close()


def _draw_band_text(img: Image.Image, text: str, *,
                    y_frac: float, fill, band_alpha: int = 160,
                    base_size: int = 120, max_lines: int = 3) -> Image.Image:
    """Centered banner with text at given vertical fraction."""
    if not text:
        return img
    img = img.convert("RGBA")
    draw = ImageDraw.Draw(img, "RGBA")
    max_w = W - 2 * MARGIN
    size, font = base_size, None
    while size >= 60:
        font = _load_font(size)
        lines = _wrap_lines(draw, text, font, max_w)
        if len(lines) <= max_lines:
            break
        size -= 8
    lines = _wrap_lines(draw, text, font, max_w)
    line_h = size + 18
    total_h = line_h * len(lines)
    y = int(H * y_frac) - total_h // 2

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ov = ImageDraw.Draw(overlay)
    pad = 30
    ov.rectangle([0, y - pad, W, y + total_h + pad], fill=(0, 0, 0, band_alpha))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    cy = y
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        w = bbox[2] - bbox[0]
        x = (W - w) // 2
        for dx in (-5, -3, 0, 3, 5):
            for dy in (-5, -3, 0, 3, 5):
                if dx or dy:
                    draw.text((x + dx, cy + dy), line, font=font, fill=(0, 0, 0, 255))
        draw.text((x, cy), line, font=font, fill=fill + (255,))
        cy += line_h
    return img.convert("RGB")


def _variant_a(base: Image.Image, hook: str) -> Image.Image:
    """Top banner, yellow (current default)."""
    return _draw_band_text(base.copy(), hook, y_frac=0.22, fill=YELLOW, base_size=120)


def _variant_b(base: Image.Image, hook: str) -> Image.Image:
    """Bottom banner, magenta, bigger."""
    return _draw_band_text(base.copy(), hook, y_frac=0.78,
                           fill=ACCENT_MAGENTA, base_size=140, max_lines=2)


def _variant_c(base: Image.Image, hook: str) -> Image.Image:
    """Neon border + centered white text on darkened background."""
    img = base.copy().convert("RGBA")
    # Darken whole image so center text reads.
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 90))
    img = Image.alpha_composite(img, overlay)
    # Neon magenta inner border.
    draw = ImageDraw.Draw(img, "RGBA")
    border = 22
    for i in range(border):
        alpha = int(255 * (1 - i / border) ** 2)
        draw.rectangle([i, i, W - 1 - i, H - 1 - i],
                       outline=ACCENT_MAGENTA + (alpha,), width=1)
    img = img.convert("RGB")
    return _draw_band_text(img, hook, y_frac=0.5,
                           fill=(255, 255, 255), base_size=150,
                           band_alpha=110, max_lines=3)


def generate_variants(video_path: str, video_id: int, script: str = "", topic: str = "") -> list[str]:
    """Returns paths of 3 thumbnail variants. The first one is the primary.
    Uses an LLM-generated short hook (cached per video_id) if `topic` is given;
    falls back to the first sentence of the script."""
    out_dir = settings.PROJECT_ROOT / "output" / "thumbnails" / str(video_id)
    out_dir.mkdir(parents=True, exist_ok=True)

    base = _pick_best_frame(video_path)
    hook = ""
    if topic:
        try:
            from core.thumbnail_hook import generate_hook as _llm_thumb_hook
            hook = _llm_thumb_hook(topic, script, video_id)
        except Exception as e:
            logger.warning(f"thumbnail_variants: LLM hook failed ({e}); fallback")
    if not hook:
        hook = _hook_from_script(script) if script else ""

    paths = []
    for letter, fn in [("a", _variant_a), ("b", _variant_b), ("c", _variant_c)]:
        out = out_dir / f"{letter}.jpg"
        try:
            fn(base, hook).save(str(out), "JPEG", quality=92, optimize=True)
            paths.append(str(out))
        except Exception as e:
            logger.warning(f"thumbnail variant {letter} failed: {e}")

    logger.info(f"Thumbnail variants: {len(paths)} saved to {out_dir}")
    return paths
