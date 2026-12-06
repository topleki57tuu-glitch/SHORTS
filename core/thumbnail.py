"""
Pick the best thumbnail frame, overlay a bold hook-text headline,
save as JPG. Used as YouTube custom thumbnail (primary CTR lever on Shorts).

Strategy:
  1. Sample N frames from the middle 60% of the video.
  2. Score each by brightness + saturation + edge-contrast (avoids flat/boring).
  3. Take best frame and overlay a centered hook-text banner (yellow w/ outline).
  4. Save as JPEG quality 92.
"""

import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import settings
from core.logger import logger


W, H = 1080, 1920
MARGIN = 70


def _hook_from_script(script: str, max_len: int = 60) -> str:
    """First sentence, trimmed. Returns '' if script empty."""
    if not script:
        return ""
    text = re.sub(r"\[[^\]]+\]", " ", script)
    text = re.sub(r"\*+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    hook = (m.group(1) if m else text[:max_len]).strip().rstrip(".?!")
    # Keep it short enough to be readable as overlay.
    if len(hook) > max_len:
        # Hard cut at word boundary.
        cut = hook[:max_len].rsplit(" ", 1)[0]
        hook = cut + "…"
    return hook.upper()


def _score_frame(arr: np.ndarray) -> float:
    """Composite score: brightness + color variety + edge contrast + face boost.

    The face boost (0..200) is added when `cv2` is installed; otherwise it's
    a no-op and the score reduces to the original heuristic. See
    `core.face_score` for installation notes.
    """
    gray = arr.mean(axis=2)
    brightness = float(gray.mean())
    color_var = float(arr.std())
    # Cheap edge metric via vertical/horizontal gradient.
    dx = np.abs(np.diff(gray, axis=1)).mean()
    dy = np.abs(np.diff(gray, axis=0)).mean()
    edges = float(dx + dy)
    base = brightness * 0.5 + color_var * 1.0 + edges * 2.0
    # Face presence is the single biggest CTR lever; heavily weighted.
    try:
        from core.face_score import face_boost
        # face detector wants uint8; arr is float32 here for variance math.
        boost = face_boost(arr.astype(np.uint8))
    except Exception:
        boost = 0.0
    return base + boost


def _wrap_lines(draw, text, font, max_w):
    words = text.split()
    lines, cur = [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if draw.textbbox((0, 0), test, font=font)[2] <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _load_font(size: int):
    for name in ["arialbd.ttf", "segoeuib.ttf", "arial.ttf", "segoeui.ttf"]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_hook(img: Image.Image, hook: str) -> Image.Image:
    """Draw the hook as a centered banner in the top third with viral enhancements."""
    if not hook:
        return img
    draw = ImageDraw.Draw(img, "RGBA")
    max_w = W - 2 * MARGIN

    # Shrink-to-fit font.
    size, font = 120, None
    while size >= 70:
        font = _load_font(size)
        lines = _wrap_lines(draw, hook, font, max_w)
        if len(lines) <= 3:
            break
        size -= 8
    lines = _wrap_lines(draw, hook, font, max_w)
    line_h = size + 18
    total_h = line_h * len(lines)
    y = int(H * 0.18)  # top third

    # Semi-transparent dark band behind text for contrast.
    band_pad = 28
    band_y0 = y - band_pad
    band_y1 = y + total_h + band_pad
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)
    ov_draw.rectangle([0, band_y0, W, band_y1], fill=(0, 0, 0, 140))
    img = Image.alpha_composite(img.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(img, "RGBA")

    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        w = bbox[2] - bbox[0]
        x = (W - w) // 2
        # Heavy black stroke
        for dx in (-5, -3, 0, 3, 5):
            for dy in (-5, -3, 0, 3, 5):
                if dx or dy:
                    draw.text((x + dx, y + dy), line, font=font, fill=(0, 0, 0, 255))
        draw.text((x, y), line, font=font, fill=(255, 232, 0, 255))
        y += line_h

    # VIRAL ENHANCEMENT: Add emoji based on sentiment
    emoji = _pick_viral_emoji(hook)
    if emoji:
        try:
            emoji_font = _load_font(140)
            emoji_bbox = draw.textbbox((0, 0), emoji, font=emoji_font)
            emoji_x = W - emoji_bbox[2] - 60
            emoji_y = band_y0 - 20
            # Draw emoji with glow effect
            for offset in range(8, 0, -2):
                alpha = int(255 * (offset / 8) * 0.3)
                draw.text((emoji_x, emoji_y), emoji, font=emoji_font,
                         fill=(255, 255, 255, alpha))
            draw.text((emoji_x, emoji_y), emoji, font=emoji_font, fill=(255, 255, 255, 255))
        except Exception:
            pass

    # VIRAL ENHANCEMENT: Add red arrow/circle for curiosity
    _add_attention_marker(draw)

    return img.convert("RGB")


def _pick_viral_emoji(text: str) -> str:
    """Pick high-emotion emoji based on hook content."""
    text_lower = text.lower()

    # Shock/Warning (highest CTR)
    if any(w in text_lower for w in ["ошибк", "опасн", "не делай", "стоп", "внимани"]):
        return "😱"

    # Curiosity/Mystery (second highest)
    if any(w in text_lower for w in ["секрет", "узна", "скрыва", "почему", "как так"]):
        return "🤯"

    # Success/Speed (third)
    if any(w in text_lower for w in ["быстр", "улучш", "прокач", "x раз", "ускор"]):
        return "🚀"

    # Question mark for questions
    if "?" in text:
        return "❓"

    # Numbers (stats feel trustworthy)
    if any(c.isdigit() for c in text):
        return "📊"

    return ""


def _add_attention_marker(draw: ImageDraw.Draw):
    """Add red circle or arrow to draw eye (MrBeast technique)."""
    # Red circle in bottom-right corner (points to subscribe area)
    x, y = W - 180, H - 280
    r = 70

    # Draw thick red circle
    for thickness in range(10):
        alpha = int(255 * (1 - thickness / 10))
        draw.ellipse(
            [x - r - thickness, y - r - thickness, x + r + thickness, y + r + thickness],
            outline=(255, 0, 0, alpha),
            width=3
        )

    # Optional: add "!" inside circle for extra attention
    try:
        marker_font = _load_font(100)
        draw.text((x - 20, y - 50), "!", font=marker_font, fill=(255, 0, 0, 255))
    except Exception:
        pass


def _face_focused_crop(arr: np.ndarray) -> np.ndarray | None:
    """When a face is detected, return a 9:16 crop centered on the face,
    expanded ~3x the face bbox so head + shoulders are visible. Faces in
    thumbnails roughly double CTR, but only when they're large enough to
    read at feed-thumbnail size. Returns None when no face / cv2 missing.
    """
    try:
        from core.face_score import detect_faces
    except Exception:
        return None
    boxes = detect_faces(arr.astype(np.uint8))
    if not boxes:
        return None
    # Pick the largest face — group thumbnails feel chaotic, single-face wins.
    boxes_sorted = sorted(boxes, key=lambda b: b[2] * b[3], reverse=True)
    fx, fy, fw, fh = boxes_sorted[0]
    if fw * fh < 80 * 80:
        return None  # too small to anchor on

    src_h, src_w = arr.shape[:2]
    target_aspect = W / H  # 1080/1920 = 0.5625

    # Aim for face to occupy ~30% of the height.
    crop_h = int(min(src_h, fh / 0.30))
    crop_w = int(crop_h * target_aspect)
    if crop_w > src_w:
        crop_w = src_w
        crop_h = int(crop_w / target_aspect)
    # Center on face (slightly above for head room).
    cx = fx + fw // 2
    cy = fy + fh // 2 - int(fh * 0.25)
    x0 = max(0, min(src_w - crop_w, cx - crop_w // 2))
    y0 = max(0, min(src_h - crop_h, cy - crop_h // 2))
    return arr[y0:y0 + crop_h, x0:x0 + crop_w]


def extract(video_path: str, video_id: int, samples: int = 10, hook: str = "") -> str:
    """Extract best frame, overlay hook text, save as JPG."""
    from moviepy.editor import VideoFileClip

    out_dir = settings.PROJECT_ROOT / "output" / "thumbnails"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"thumb_{video_id}.jpg"

    clip = VideoFileClip(video_path)
    try:
        dur = clip.duration or 1.0
        t_start, t_end = dur * 0.2, dur * 0.8
        times = np.linspace(t_start, t_end, samples)

        best_score, best_frame = -1.0, None
        for t in times:
            try:
                f = clip.get_frame(float(t))
            except Exception:
                continue
            score = _score_frame(f.astype(np.float32))
            if score > best_score:
                best_score, best_frame = score, f

        if best_frame is None:
            best_frame = clip.get_frame(dur / 2)

        # Face-zoom crop — only if cv2 found a meaningful face. Otherwise
        # fall through to the legacy whole-frame resize.
        face_cropped = False
        if getattr(settings, "THUMBNAIL_FACE_ZOOM", True):
            cropped = _face_focused_crop(best_frame)
            if cropped is not None and cropped.size > 0:
                best_frame = cropped
                face_cropped = True

        img = Image.fromarray(best_frame)
        if img.size != (W, H):
            img = img.resize((W, H), Image.LANCZOS)

        # VIRAL ENHANCEMENT: Aggressive color grading for scroll-stopping impact
        from PIL import ImageEnhance

        # Saturation boost (+35% vs original subtle bump)
        enhancer = ImageEnhance.Color(img)
        img = enhancer.enhance(1.35)

        # Contrast boost for "pop"
        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(1.25)

        # Sharpness for clarity at thumbnail size
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=130, threshold=3))

        if hook:
            img = _draw_hook(img, hook)

        img.save(str(out_path), "JPEG", quality=92, optimize=True)
    finally:
        clip.close()

    logger.info(
        f"Thumbnail: saved {out_path.name} "
        f"(score={best_score:.1f}, hook={'yes' if hook else 'no'}, "
        f"face_zoom={'yes' if face_cropped else 'no'})"
    )
    return str(out_path)
