"""
Viral thumbnail generator — high-CTR thumbnails for YouTube Shorts.

Strategy:
1. Face detection + zoom (2x CTR boost per YouTube studies)
2. High-contrast text overlay with emotion words
3. Bright color grading (saturation +30%, vibrance +20%)
4. Red arrow / circle on focal point
5. Question marks / exclamation overlays for curiosity

Used by: core/thumbnail_generator.py (replaces basic frame extraction)
"""

from pathlib import Path
from typing import Optional
import tempfile

from loguru import logger

try:
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont, ImageEnhance, ImageFilter
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False
    logger.warning("viral_thumbnail: opencv-python not available, face zoom disabled")


def generate_viral_thumbnail(
    video_path: str,
    output_path: str,
    text_overlay: Optional[str] = None,
    add_emoji: bool = True,
    face_zoom: bool = True,
) -> bool:
    """
    Generate a high-CTR thumbnail from video frame.

    Args:
        video_path: Path to the rendered video
        output_path: Where to save the thumbnail
        text_overlay: Optional text (from title, first 3-4 words)
        add_emoji: Add 😱/🤯/🚀 based on text sentiment
        face_zoom: Detect and zoom to face if present

    Returns:
        True if successful, False otherwise
    """
    if not CV2_AVAILABLE:
        logger.warning("viral_thumbnail: falling back to basic extraction")
        return _fallback_thumbnail(video_path, output_path)

    try:
        # Extract middle frame (most stable content)
        cap = cv2.VideoCapture(video_path)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        target_frame = total_frames // 2

        cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
        ret, frame = cap.read()
        cap.release()

        if not ret or frame is None:
            return _fallback_thumbnail(video_path, output_path)

        # Convert BGR to RGB
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(frame_rgb)

        # 1. Face detection + zoom
        if face_zoom:
            img = _apply_face_zoom(frame, img)

        # 2. High-contrast color grading
        img = _apply_color_boost(img)

        # 3. Text overlay with emotion
        if text_overlay:
            img = _add_text_overlay(img, text_overlay, add_emoji)

        # 4. Add visual hooks (arrow/circle on interesting regions)
        img = _add_visual_hooks(img)

        # Save as high-quality JPEG
        img.save(output_path, "JPEG", quality=95, optimize=True)
        logger.info(f"viral_thumbnail: saved to {output_path}")
        return True

    except Exception as e:
        logger.error(f"viral_thumbnail failed: {e}")
        return _fallback_thumbnail(video_path, output_path)


def _apply_face_zoom(frame: np.ndarray, img: Image.Image) -> Image.Image:
    """Detect face and crop to head+shoulders if found."""
    try:
        # Use Haar cascade for face detection
        face_cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'
        )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, 1.1, 4)

        if len(faces) > 0:
            # Take largest face
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])

            # Expand to head + shoulders (1.5x height, 1.3x width)
            center_x, center_y = x + w // 2, y + h // 2
            crop_w = int(w * 1.3)
            crop_h = int(h * 1.5)

            x1 = max(0, center_x - crop_w // 2)
            y1 = max(0, center_y - crop_h // 2)
            x2 = min(img.width, center_x + crop_w // 2)
            y2 = min(img.height, center_y + crop_h // 2)

            img = img.crop((x1, y1, x2, y2))
            # Resize back to 1080x1920 (Shorts aspect)
            img = img.resize((1080, 1920), Image.Resampling.LANCZOS)
            logger.debug("viral_thumbnail: applied face zoom")
    except Exception as e:
        logger.warning(f"viral_thumbnail: face detection failed ({e})")

    return img


def _apply_color_boost(img: Image.Image) -> Image.Image:
    """High-contrast, saturated colors for scroll-stopping impact."""
    # Increase saturation (+30%)
    enhancer = ImageEnhance.Color(img)
    img = enhancer.enhance(1.3)

    # Increase contrast (+20%)
    enhancer = ImageEnhance.Contrast(img)
    img = enhancer.enhance(1.2)

    # Slight sharpness boost
    enhancer = ImageEnhance.Sharpness(img)
    img = enhancer.enhance(1.15)

    return img


def _add_text_overlay(
    img: Image.Image,
    text: str,
    add_emoji: bool
) -> Image.Image:
    """Add large, high-contrast text at top with emotion emoji."""
    draw = ImageDraw.Draw(img)

    # Try to load a bold font, fall back to default
    try:
        font = ImageFont.truetype("arialbd.ttf", 120)
    except Exception:
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 120)
        except Exception:
            font = ImageFont.load_default()

    # Pick emoji based on text sentiment
    emoji = ""
    if add_emoji:
        text_lower = text.lower()
        if any(w in text_lower for w in ["шок", "невероятн", "сенсац", "ошибк"]):
            emoji = " 😱"
        elif any(w in text_lower for w in ["секрет", "узна", "откр"]):
            emoji = " 🤯"
        elif any(w in text_lower for w in ["быстр", "улучш", "прокач"]):
            emoji = " 🚀"

    text_with_emoji = text + emoji

    # Multi-line wrap if needed
    words = text_with_emoji.split()
    lines = []
    current_line = []

    for word in words:
        test_line = " ".join(current_line + [word])
        bbox = draw.textbbox((0, 0), test_line, font=font)
        if bbox[2] - bbox[0] > img.width - 80:
            if current_line:
                lines.append(" ".join(current_line))
                current_line = [word]
        else:
            current_line.append(word)

    if current_line:
        lines.append(" ".join(current_line))

    # Draw text with thick black outline + yellow fill (high contrast)
    y_offset = 80
    for line in lines[:2]:  # Max 2 lines
        bbox = draw.textbbox((0, 0), line, font=font)
        text_w = bbox[2] - bbox[0]
        x = (img.width - text_w) // 2

        # Black outline (thick for readability)
        outline_width = 8
        for dx in range(-outline_width, outline_width + 1):
            for dy in range(-outline_width, outline_width + 1):
                if dx*dx + dy*dy <= outline_width*outline_width:
                    draw.text((x + dx, y_offset + dy), line, font=font, fill="black")

        # Yellow text (visibility king)
        draw.text((x, y_offset), line, font=font, fill="#FFD700")
        y_offset += 140

    return img


def _add_visual_hooks(img: Image.Image) -> Image.Image:
    """Add red arrow or circle to draw eye to focal point."""
    draw = ImageDraw.Draw(img)

    # Red circle in bottom-right (draws eye to CTA region)
    x, y = img.width - 250, img.height - 350
    r = 80

    # Draw thick red circle
    for thickness in range(12):
        draw.ellipse(
            [x - r - thickness, y - r - thickness, x + r + thickness, y + r + thickness],
            outline="#FF0000"
        )

    return img


def _fallback_thumbnail(video_path: str, output_path: str) -> bool:
    """Extract simple middle frame when CV2 unavailable."""
    try:
        from moviepy.editor import VideoFileClip

        clip = VideoFileClip(video_path)
        frame_time = clip.duration / 2
        frame = clip.get_frame(frame_time)
        clip.close()

        img = Image.fromarray(frame)
        img.save(output_path, "JPEG", quality=90)
        return True
    except Exception as e:
        logger.error(f"viral_thumbnail fallback failed: {e}")
        return False


def test_thumbnail():
    """Quick smoke test."""
    print("viral_thumbnail module loaded successfully")
    print(f"CV2 available: {CV2_AVAILABLE}")


if __name__ == "__main__":
    test_thumbnail()
