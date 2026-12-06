"""
End-screen optimizer for long-form crossposts (EE).

Shorts on YouTube don't render proper end-screen elements — but when we
crosspost the same video as a long-form upload (or as a TikTok / IG Reel
with an "outro" extension), an additional 8–20s end-screen FRAME with:

  - 2 video thumbnails (next-best video + most-recent series episode)
  - Subscribe button placeholder (top-right)
  - Channel handle banner

dramatically lifts session-watch-time on the long-form variant. This
module produces a static PNG end-screen that the cross-post export
bundle can suffix to the MP4.

The actual MP4 concatenation happens in `cross_post_export.py` via
moviepy. This module is just the renderer + frame selector.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config import settings
from core.db import db
from core.models import Video, VideoStatus
from core.logger import logger


DEFAULT_DURATION_S = 12.0
WIDTH, HEIGHT = 1080, 1920   # vertical render for Shorts cross-post; horizontal flips below
HORIZONTAL_W, HORIZONTAL_H = 1920, 1080
OUT_DIR = Path("data/end_screens")


def _load_font(size: int):
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _pick_recommended_videos(*, exclude_id: str | None = None,
                             k: int = 2) -> list[Video]:
    """Pick recommendation candidates: top retention from last 30 days."""
    horizon = datetime.now(timezone.utc) - timedelta(days=30)
    with db.get_session() as s:
        q = (
            s.query(Video)
            .filter(Video.status == VideoStatus.PUBLISHED)
            .filter(Video.external_id.isnot(None))
            .filter(Video.published_at >= horizon)
        )
        if exclude_id:
            q = q.filter(Video.external_id != exclude_id)
        rows = q.order_by(Video.avg_view_pct.desc().nullslast()).limit(20).all()
    if not rows:
        return []
    # Prefer top-3 then sample to add diversity.
    head = rows[:3]
    rest = rows[3:]
    picks = list(head[:1])
    if rest:
        picks.append(random.choice(rest))
    return picks[:k]


def _render(*, channel_handle: str, recs: list[Video], orientation: str = "vertical") -> np.ndarray:
    w, h = (WIDTH, HEIGHT) if orientation == "vertical" else (HORIZONTAL_W, HORIZONTAL_H)
    img = Image.new("RGB", (w, h), (10, 10, 14))
    draw = ImageDraw.Draw(img)
    # Channel handle banner — top.
    f_handle = _load_font(int(h * 0.05))
    handle_text = f"▶ {channel_handle}" if channel_handle else "▶ Subscribe"
    try:
        tw = draw.textlength(handle_text, font=f_handle)
    except AttributeError:
        tw = f_handle.getsize(handle_text)[0]
    draw.text(((w - tw) // 2, int(h * 0.05)), handle_text, font=f_handle, fill=(255, 215, 0))
    # Subscribe button placeholder — bottom CTA.
    sub_text = "Subscribe →"
    f_sub = _load_font(int(h * 0.04))
    try:
        sw = draw.textlength(sub_text, font=f_sub)
    except AttributeError:
        sw = f_sub.getsize(sub_text)[0]
    pad = 30
    sub_x = (w - int(sw) - 2 * pad) // 2
    sub_y = int(h * 0.85)
    draw.rounded_rectangle(
        (sub_x, sub_y, sub_x + int(sw) + 2 * pad, sub_y + int(h * 0.06)),
        radius=20, fill=(220, 50, 50),
    )
    draw.text((sub_x + pad, sub_y + 12), sub_text, font=f_sub, fill=(255, 255, 255))
    # Recommended thumbs — two rectangles with topic labels.
    f_topic = _load_font(int(h * 0.025))
    if recs:
        slot_h = int(h * 0.30)
        slot_w = (w - 4 * pad) // 2 if orientation == "horizontal" else (w - 2 * pad)
        y0 = int(h * 0.20)
        for i, v in enumerate(recs[:2]):
            if orientation == "horizontal":
                x0 = pad + i * (slot_w + 2 * pad)
                y = y0
            else:
                x0 = pad
                y = y0 + i * (slot_h + 30)
            draw.rounded_rectangle(
                (x0, y, x0 + slot_w, y + slot_h), radius=18,
                fill=(35, 35, 45), outline=(255, 215, 0), width=3,
            )
            label = (v.topic or "Watch next")[:40]
            draw.text((x0 + 20, y + slot_h - int(h * 0.04)), label,
                      font=f_topic, fill=(255, 255, 255))
    return np.array(img)


def render_to_path(*, exclude_id: str | None = None,
                   orientation: str = "vertical") -> Path | None:
    """Render and save an end-screen PNG. Returns path or None if disabled."""
    if not getattr(settings, "END_SCREEN_ENABLED", True):
        return None
    handle = getattr(settings, "YOUTUBE_CHANNEL_HANDLE", "") or "@your_channel"
    recs = _pick_recommended_videos(exclude_id=exclude_id, k=2)
    arr = _render(channel_handle=handle, recs=recs, orientation=orientation)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"endscreen_{orientation}_{int(datetime.now().timestamp())}.png"
    out = OUT_DIR / fname
    Image.fromarray(arr).save(out)
    logger.info(
        f"end_screen: rendered {orientation} {len(recs)} recs -> {out.name}"
    )
    return out


__all__ = ["render_to_path", "DEFAULT_DURATION_S"]
