"""
Next-video filmstrip teaser (DF).

Last ~1.5s overlay showing 3 mini-frames extracted from a previous
video file (3 frames at 25/50/75% of duration, side-by-side strip).
Drives swipe-to-channel and binge sessions in a way no static
thumbnail can.

Source pick priority:
  1. Next series episode if its mp4 already exists (rare but ideal).
  2. Most-recent published video by the channel that's NOT this video.

Renders the strip as a lower-third pill (above subtitle area) with a
"СМОТРИ ЭТО СЛЕДУЮЩИМ" label. Stacks gracefully with `replay_bait`
(CF) — replay-bait paints the message, DF paints the visual proof.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


DEFAULT_TEASER_S = 1.6
STRIP_FRAME_OFFSETS = (0.25, 0.50, 0.75)


def _load_font(size: int):
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _extract_frames(video_path: str) -> list[Image.Image]:
    """Pull 3 PIL frames at 25/50/75% of the source's duration."""
    try:
        from moviepy.editor import VideoFileClip
    except Exception as e:
        logger.debug(f"next_video_teaser: moviepy missing ({e})")
        return []
    out: list[Image.Image] = []
    try:
        with VideoFileClip(video_path) as clip:
            dur = float(clip.duration or 0.0)
            if dur <= 1.0:
                return []
            for off in STRIP_FRAME_OFFSETS:
                t = max(0.1, min(dur - 0.1, dur * off))
                arr = clip.get_frame(t)
                out.append(Image.fromarray(arr).convert("RGB"))
    except Exception as e:
        logger.debug(f"next_video_teaser: frame extract failed ({e})")
        return []
    return out


def _pick_source(*, current_video_id: int) -> tuple[str, str] | None:
    """Return (video_path, title) of a teaser source, or None."""
    try:
        from core.db import db
        from core.models import Video, VideoStatus
    except Exception:
        return None
    try:
        # Materialise rows INSIDE the session — accessing .topic / .video_path
        # after `with` exits triggers DetachedInstanceError, which silently
        # drops the teaser feature on every published video.
        with db.get_session() as s:
            rows = (
                s.query(Video.video_path, Video.topic)
                .filter(Video.id != int(current_video_id))
                .filter(Video.status == VideoStatus.PUBLISHED)
                .filter(Video.video_path.isnot(None))
                .order_by(Video.published_at.desc().nullslast())
                .limit(5)
                .all()
            )
        for video_path, topic in rows:
            if video_path and Path(video_path).exists():
                return (video_path, topic or "Следующее видео")
    except Exception as e:
        logger.debug(f"next_video_teaser: source pick failed ({e})")
    return None


def render_teaser(*, frames: list[Image.Image], title: str,
                  width: int, height: int) -> np.ndarray:
    """3-frame filmstrip + label. Transparent background outside the card."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    if not frames:
        return np.array(img)
    n = min(3, len(frames))
    card_w = width - 100
    gap = 18
    frame_w = (card_w - gap * (n - 1)) // n
    frame_h = int(frame_w * 16 / 9)  # portrait crop ratio
    card_h = frame_h + 160  # room for label + handle
    card_x = (width - card_w) // 2
    card_y = int(height * 0.18)
    # Background pill.
    try:
        draw.rounded_rectangle(
            (card_x, card_y, card_x + card_w, card_y + card_h),
            radius=28, fill=(8, 10, 24, 230),
            outline=(255, 232, 0, 255), width=4,
        )
    except AttributeError:
        draw.rectangle(
            (card_x, card_y, card_x + card_w, card_y + card_h),
            fill=(8, 10, 24, 230),
        )
    # Filmstrip frames.
    fy = card_y + 22
    fx = card_x + (card_w - (frame_w * n + gap * (n - 1))) // 2
    for f in frames[:n]:
        # Center-crop to portrait then resize.
        ow, oh = f.size
        target_ar = frame_w / frame_h
        cur_ar = ow / oh
        if cur_ar > target_ar:
            new_w = int(oh * target_ar)
            f = f.crop(((ow - new_w) // 2, 0,
                        (ow - new_w) // 2 + new_w, oh))
        else:
            new_h = int(ow / target_ar)
            f = f.crop((0, (oh - new_h) // 2,
                        ow, (oh - new_h) // 2 + new_h))
        f = f.resize((frame_w, frame_h), Image.Resampling.LANCZOS)
        # Rounded mask.
        mask = Image.new("L", (frame_w, frame_h), 0)
        try:
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, frame_w, frame_h), radius=14, fill=255,
            )
        except AttributeError:
            ImageDraw.Draw(mask).rectangle(
                (0, 0, frame_w, frame_h), fill=255,
            )
        img.paste(f, (fx, fy), mask)
        fx += frame_w + gap
    # Label.
    label = "СМОТРИ ЭТО СЛЕДУЮЩИМ"
    lf = _load_font(38)
    lb = draw.textbbox((0, 0), label, font=lf)
    lx = card_x + (card_w - (lb[2] - lb[0])) // 2
    ly = card_y + frame_h + 38
    draw.text((lx, ly), label, font=lf, fill=(255, 232, 0, 255))
    # Title.
    title_clean = (title or "")[:60]
    tf = _load_font(34)
    tb = draw.textbbox((0, 0), title_clean, font=tf)
    tx = card_x + (card_w - (tb[2] - tb[0])) // 2
    ty = ly + 50
    for dx in (-1, 1):
        for dy in (-1, 1):
            draw.text((tx + dx, ty + dy), title_clean, font=tf,
                      fill=(0, 0, 0, 255))
    draw.text((tx, ty), title_clean, font=tf, fill=(255, 255, 255, 255))
    return np.array(img)


def build_overlay(*, ImageClip, video_id: int,
                  width: int, height: int, duration_s: float,
                  teaser_dur: float = DEFAULT_TEASER_S):
    """Return a single ImageClip overlay or None."""
    if duration_s < teaser_dur + 1.0:
        return None
    src = _pick_source(current_video_id=int(video_id))
    if not src:
        logger.debug("next_video_teaser: no source video found")
        return None
    src_path, title = src
    frames = _extract_frames(src_path)
    if not frames:
        return None
    try:
        frame = render_teaser(
            frames=frames, title=title,
            width=width, height=height,
        )
        clip = (
            ImageClip(frame)
            .set_start(max(0.0, duration_s - teaser_dur))
            .set_duration(teaser_dur)
        )
        try:
            clip = clip.crossfadein(0.25)
        except Exception:
            pass
        logger.info(
            f"next_video_teaser: overlay built from "
            f"'{Path(src_path).name}' (3 frames, {teaser_dur:.1f}s)"
        )
        return clip
    except Exception as e:
        logger.debug(f"next_video_teaser: build failed ({e})")
        return None
