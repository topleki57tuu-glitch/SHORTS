"""
Animated subscribe CTA overlay — appears in last 2 seconds with red arrow
pointing to subscribe button and pulsating animation.

Based on MrBeast/Ali Abdaal techniques: visual + audio cue = 2-3x sub rate.

Usage: called from video_composer.py after all other overlays applied.
"""

from pathlib import Path
from typing import Tuple
import numpy as np

from PIL import Image, ImageDraw, ImageFont
from moviepy.editor import ImageClip, CompositeVideoClip, AudioFileClip
from loguru import logger

from config import settings


W, H = 1080, 1920  # Shorts dimensions


def create_subscribe_overlay(
    duration: float = 2.0,
    position: str = "bottom_right",
    add_sfx: bool = True
) -> Tuple[ImageClip, str]:
    """
    Create animated subscribe button overlay.

    Args:
        duration: How long the CTA stays on screen
        position: Where to place (bottom_right recommended for YT Shorts)
        add_sfx: Include attention-grabbing sound effect

    Returns:
        (ImageClip with make_frame animation, path to SFX file or None)
    """

    # PRE-RENDER TEXT
    try:
        font = ImageFont.truetype("arialbd.ttf", 70)
    except:
        font = ImageFont.load_default()
        
    text = "ПОДПИШИСЬ"
    dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox = dummy_draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    
    pad = 20
    text_img = Image.new("RGBA", (text_w + pad * 2, text_h + pad * 2), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(text_img)
    text_x = pad
    text_y = pad
    
    # Glow effect
    for glow_r in range(10, 0, -2):
        glow_alpha = int(100 * (glow_r / 10))
        for dx in range(-glow_r, glow_r + 1, 2):
            for dy in range(-glow_r, glow_r + 1, 2):
                if dx*dx + dy*dy <= glow_r*glow_r:
                    tdraw.text((text_x + dx, text_y + dy), text, font=font, fill=(255, 255, 255, glow_alpha))
                    
    # Main text (white with red outline)
    for dx in [-3, -2, 0, 2, 3]:
        for dy in [-3, -2, 0, 2, 3]:
            if dx or dy:
                tdraw.text((text_x + dx, text_y + dy), text, font=font, fill=(255, 0, 0, 255))
                
    tdraw.text((text_x, text_y), text, font=font, fill=(255, 255, 255, 255))

    # Generate frames for pulsating animation
    def make_frame(t):
        """Generate frame at time t with pulsating effect."""
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Pulsating scale (1.0 -> 1.15 -> 1.0, 60 BPM)
        pulse = 1.0 + 0.15 * abs(np.sin(t * 3.14 * 2))  # 2 cycles per second

        # Position (bottom-right, avoiding YT UI)
        if position == "bottom_right":
            x, y = W - 300, H - 400
        elif position == "bottom_left":
            x, y = 300, H - 400
        else:
            x, y = W // 2, H - 400

        # Red arrow pointing up (to subscribe button)
        arrow_points = _draw_arrow(draw, x, y - 100, pulse)

        # Paste pre-rendered text with scaling
        scaled_w = int(text_img.width * pulse)
        scaled_h = int(text_img.height * pulse)
        if scaled_w > 0 and scaled_h > 0:
            scaled_text = text_img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
            
            # Center under arrow
            paste_x = x - scaled_w // 2
            paste_y = y + 20
            
            img.paste(scaled_text, (paste_x, paste_y), scaled_text)

        # Convert to numpy array
        return np.array(img)

    # MoviePy's CompositeVideoClip rejects RGBA frames (would crash with
    # "could not broadcast (H, W, 4) into (H, W, 3)"). Split the RGBA
    # canvas into an RGB clip + an ``ismask=True`` clip carrying the alpha.
    from moviepy.video.VideoClip import VideoClip
    import functools

    @functools.lru_cache(maxsize=32)
    def _rgba_for(t: float) -> np.ndarray:
        return make_frame(t)

    def make_frame_rgb(t):
        return _rgba_for(t)[:, :, :3]

    def make_frame_mask(t):
        return _rgba_for(t)[:, :, 3].astype("float32") / 255.0

    mask_clip = VideoClip(make_frame_mask, ismask=True, duration=duration)
    clip = VideoClip(make_frame_rgb, duration=duration).set_mask(mask_clip).set_fps(30)

    # SFX path (notification bell sound)
    sfx_path = None
    if add_sfx:
        sfx_candidates = [
            settings.PROJECT_ROOT / "assets" / "sfx" / "subscribe_bell.mp3",
            settings.PROJECT_ROOT / "assets" / "sfx" / "notification.mp3",
            settings.PROJECT_ROOT / "assets" / "sfx" / "pop_2.mp3",
        ]
        for sfx in sfx_candidates:
            if sfx.exists():
                sfx_path = str(sfx)
                break

    logger.debug(f"subscribe_cta: created overlay (dur={duration}s, sfx={'yes' if sfx_path else 'no'})")
    return clip, sfx_path


def _draw_arrow(draw: ImageDraw.Draw, x: int, y: int, scale: float = 1.0):
    """Draw red arrow pointing upward with scale animation."""
    # Arrow dimensions (scaled)
    w = int(40 * scale)
    h = int(120 * scale)
    head_h = int(60 * scale)

    # Arrow shaft (vertical rectangle)
    shaft_x1 = x - w // 2
    shaft_y1 = y
    shaft_x2 = x + w // 2
    shaft_y2 = y + h

    # Draw shaft with outline
    for thickness in range(8, 0, -1):
        alpha = int(255 * (thickness / 8))
        draw.rectangle(
            [shaft_x1 - thickness, shaft_y1 - thickness,
             shaft_x2 + thickness, shaft_y2 + thickness],
            fill=(255, 0, 0, alpha)
        )

    draw.rectangle([shaft_x1, shaft_y1, shaft_x2, shaft_y2], fill=(255, 0, 0, 255))

    # Arrow head (triangle pointing up)
    head_w = int(100 * scale)
    triangle_points = [
        (x, shaft_y1 - head_h),           # Top point
        (x - head_w // 2, shaft_y1),      # Bottom left
        (x + head_w // 2, shaft_y1),      # Bottom right
    ]

    # Draw head with glow
    for glow in range(8, 0, -1):
        glow_alpha = int(200 * (glow / 8))
        glow_points = [
            (triangle_points[0][0], triangle_points[0][1] - glow),
            (triangle_points[1][0] - glow, triangle_points[1][1] + glow),
            (triangle_points[2][0] + glow, triangle_points[2][1] + glow),
        ]
        draw.polygon(glow_points, fill=(255, 100, 100, glow_alpha))

    draw.polygon(triangle_points, fill=(255, 0, 0, 255))

    return triangle_points


def add_subscribe_cta_to_video(
    base_clip: CompositeVideoClip,
    start_time: float = None,
    duration: float = 2.0
) -> CompositeVideoClip:
    """
    Add subscribe CTA overlay to existing video clip.

    Args:
        base_clip: The video to add CTA to
        start_time: When to show CTA (None = last 2 seconds)
        duration: How long to show CTA

    Returns:
        New CompositeVideoClip with CTA overlay
    """
    if not getattr(settings, "SUB_OVERLAY_ENABLED", True):
        return base_clip

    video_duration = base_clip.duration

    # Default: show in last 2 seconds
    if start_time is None:
        start_time = max(0, video_duration - duration)

    try:
        # Create CTA overlay
        cta_clip, sfx_path = create_subscribe_overlay(duration=duration)
        cta_clip = cta_clip.set_start(start_time).set_position("center")

        # Composite
        result = CompositeVideoClip([base_clip, cta_clip], size=(W, H))

        # Add SFX if available
        if sfx_path and base_clip.audio:
            try:
                sfx = AudioFileClip(sfx_path)
                sfx = sfx.set_start(start_time).volumex(0.4)

                # Mix with existing audio
                from moviepy.audio.AudioClip import CompositeAudioClip
                result = result.set_audio(
                    CompositeAudioClip([base_clip.audio, sfx])
                )
            except Exception as e:
                logger.warning(f"subscribe_cta: SFX failed ({e})")

        logger.info(f"subscribe_cta: added to video at t={start_time:.1f}s")
        return result

    except Exception as e:
        logger.error(f"subscribe_cta: overlay failed ({e})")
        return base_clip


def test_generate():
    """Generate a test frame to verify rendering."""
    from moviepy.editor import ColorClip

    # Create 5-second test clip
    base = ColorClip((W, H), color=(20, 20, 40), duration=5)

    # Add CTA at t=3s
    result = add_subscribe_cta_to_video(base, start_time=3, duration=2)

    output_path = settings.PROJECT_ROOT / "output" / "subscribe_cta_test.mp4"
    result.write_videofile(
        str(output_path),
        fps=30,
        codec="libx264",
        audio_codec="aac",
        preset="ultrafast"
    )

    print(f"Test video saved to: {output_path}")


if __name__ == "__main__":
    test_generate()
