"""
Upcoming-video teaser card.

Replaces the previous behaviour of advertising the channel's *past* top
video as the "watch next" mini-card. Past-video cards have two problems:

  1. They go stale — when an old video is deleted/unlisted, the cached
     thumbnail keeps showing for up to 12h (and the link is dead).
  2. Psychologically they advertise content the viewer has already seen
     or skipped, instead of generating curiosity for new content.

This module produces a card pointing to **the next upcoming topic** —
sourced from (in priority order):

  1. The active series' next pending episode.
  2. The next unused topic in `prompts/topics_queue.yaml`.

A branded placeholder thumbnail is auto-generated on first use (cached
to disk) so the card visually matches the upper-third pill design used
by `_render_channel_loop`. No external API calls.

The pipeline still falls back to `core.channel_top.get_top_video()` when
nothing is queued — that path remains untouched.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from config import settings
from core.logger import logger


PLACEHOLDER_DIR = settings.PROJECT_ROOT / "data" / "upcoming_thumbs"
TITLE_MAX = 80


# Tiny palette of brand-tone backgrounds; pick deterministically per topic.
_PALETTE = [
    ((24, 12, 72), (88, 24, 200)),     # deep purple
    ((10, 36, 80), (40, 120, 220)),    # blue
    ((12, 60, 40), (40, 160, 100)),    # green
    ((80, 24, 64), (200, 60, 140)),    # magenta
    ((90, 50, 8), (220, 140, 30)),     # warm orange
]


def _slug(s: str) -> str:
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE).strip().lower()
    return re.sub(r"[\s_-]+", "_", s)[:48] or "topic"


def _placeholder_thumb(title: str) -> str | None:
    """Render and cache a branded card for a topic. Returns path or None on
    any failure (caller falls back to past-video card or skips the loop).
    """
    if not title:
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as e:
        logger.debug(f"upcoming_teaser: PIL unavailable ({e})")
        return None

    PLACEHOLDER_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(title.encode("utf-8")).hexdigest()[:10]
    out = PLACEHOLDER_DIR / f"{_slug(title)}_{digest}.jpg"
    if out.exists() and out.stat().st_size > 1024:
        return str(out)

    # Pick a deterministic palette so re-renders of the same topic look the same.
    pal = _PALETTE[int(digest, 16) % len(_PALETTE)]
    W, H = 480, 270  # 16:9 — same aspect _render_channel_loop downscales to.
    img = Image.new("RGB", (W, H), pal[0])
    draw = ImageDraw.Draw(img)

    # Diagonal gradient stripes for visual interest without an external asset.
    for i in range(0, W, 6):
        t = i / W
        r = int(pal[0][0] * (1 - t) + pal[1][0] * t)
        g = int(pal[0][1] * (1 - t) + pal[1][1] * t)
        b = int(pal[0][2] * (1 - t) + pal[1][2] * t)
        draw.line([(i, 0), (i - H, H)], fill=(r, g, b), width=4)

    # "СКОРО" / "SOON" badge — top-left.
    lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
    badge = "СКОРО" if lang.startswith("ru") else "SOON"
    try:
        bf = ImageFont.truetype("arialbd.ttf", 36)
    except OSError:
        bf = ImageFont.load_default()
    draw.rectangle([18, 16, 18 + 140, 16 + 46], fill=(255, 232, 0, 255))
    bbox = draw.textbbox((0, 0), badge, font=bf)
    bx = 18 + (140 - (bbox[2] - bbox[0])) // 2
    by = 16 + (46 - (bbox[3] - bbox[1])) // 2 - 2
    draw.text((bx, by), badge, font=bf, fill=(0, 0, 0))

    # Big initial / first word as visual anchor (looks designed, not random).
    try:
        big = ImageFont.truetype("arialbd.ttf", 110)
    except OSError:
        big = ImageFont.load_default()
    initial = (title.strip().split()[:1] or [title])[0][:6].upper()
    bbox = draw.textbbox((0, 0), initial, font=big)
    ix = (W - (bbox[2] - bbox[0])) // 2
    iy = (H - (bbox[3] - bbox[1])) // 2 + 6
    # Heavy shadow for legibility.
    for dx in (-3, 3):
        for dy in (-3, 3):
            draw.text((ix + dx, iy + dy), initial, font=big, fill=(0, 0, 0))
    draw.text((ix, iy), initial, font=big, fill=(255, 255, 255))

    img.save(str(out), "JPEG", quality=88, optimize=True)
    return str(out)


def _next_series_topic() -> str | None:
    """Title of the next unrendered series episode, if a series is active."""
    try:
        from core.series import snapshot
        snap = snapshot() or {}
        for sid, s in (snap.get("series") or {}).items():
            if not s.get("active"):
                continue
            for ep in s.get("episodes") or []:
                if ep.get("status") in (None, "queued", "pending"):
                    return (ep.get("topic") or "").strip()
    except Exception as e:
        logger.debug(f"upcoming_teaser: series lookup failed ({e})")
    return None


def _next_queue_topic(exclude_topic: str = "") -> str | None:
    """Title of the next unused topic from the YAML queue."""
    try:
        from core.topic_queue import topic_queue
        cand = topic_queue.peek_next(exclude_topic=exclude_topic)
        if isinstance(cand, dict):
            return (cand.get("topic") or "").strip()
    except Exception as e:
        logger.debug(f"upcoming_teaser: queue peek failed ({e})")
    return None


def get_upcoming_card(*, exclude_topic: str = "") -> dict | None:
    """Return {'video_id','title','thumbnail_path','views'} compatible with
    the existing `_render_channel_loop` signature, or None if nothing
    suitable is queued. `views` is unused but kept for shape parity.
    """
    title = _next_series_topic()
    src = "series"
    if not title:
        title = _next_queue_topic(exclude_topic=exclude_topic)
        src = "queue"
    if not title:
        return None
    title = title[:TITLE_MAX]
    thumb = _placeholder_thumb(title)
    if not thumb:
        return None
    logger.info(f"upcoming_teaser: card from {src} -> {title[:60]!r}")
    return {
        "video_id": "",            # no clickable target — pure brand teaser
        "title": title,
        "thumbnail_path": thumb,
        "views": 0,
        "kind": "upcoming",        # lets the renderer pick the right label
    }
