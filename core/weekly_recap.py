"""
Weekly recap Short builder.

Every 7 days we pick the top-3 videos of the past week by views, splice their
first 8 seconds (hooks are usually what made them viral), prepend a 3s
"ТОП-3 ЭТОЙ НЕДЕЛИ" intro card, and publish the result as a new Short. This
gives:
  * Free content reusing assets we already produced
  * A second algorithmic pass for our best-performers (more reach)
  * A predictable cadence that habituates viewers

The resulting file lands under `output/videos/recap_<isoweek>.mp4`. A new Video
row + publish Task is created so the normal pipeline handles upload.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config import settings
from core.db import db
from core.logger import logger
from core.models import Task, Video, VideoStatus, utcnow


W, H = 1080, 1920
SEGMENT_DUR = 8.0    # seconds per top-video clip
INTRO_DUR = 3.0
LOOKBACK_DAYS = 7
TOP_N = 3
OUTPUT_DIR = settings.PROJECT_ROOT / "output" / "videos"


def _render_intro_frame() -> np.ndarray:
    """Big bold 'ТОП-3 ЭТОЙ НЕДЕЛИ' card on a deep-blue gradient."""
    img = Image.new("RGB", (W, H), (8, 10, 24))
    draw = ImageDraw.Draw(img)
    # Yellow accent bar near the top.
    draw.rectangle([60, int(H * 0.18), W - 60, int(H * 0.18) + 8], fill=(255, 232, 0))

    try:
        big = ImageFont.truetype("arialbd.ttf", 180)
        med = ImageFont.truetype("arialbd.ttf", 110)
    except OSError:
        big = ImageFont.load_default()
        med = big

    def centered(text, font, y, fill):
        bb = draw.textbbox((0, 0), text, font=font)
        tw = bb[2] - bb[0]
        x = (W - tw) // 2
        # Shadow.
        for dx in (-4, 0, 4):
            for dy in (-4, 0, 4):
                if dx or dy:
                    draw.text((x + dx, y + dy), text, font=font, fill=(0, 0, 0))
        draw.text((x, y), text, font=font, fill=fill)

    centered("ТОП-3", big, int(H * 0.32), (255, 232, 0))     # yellow
    centered("ЭТОЙ НЕДЕЛИ", big, int(H * 0.45), (255, 255, 255))
    centered("Самые залипательные", med, int(H * 0.62), (34, 211, 238))   # cyan
    centered("моменты", med, int(H * 0.69), (34, 211, 238))
    return np.array(img)


def _render_rank_overlay(rank: int) -> np.ndarray:
    """Big '#1' style label in the upper-left corner, transparent canvas."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    label = f"#{rank}"
    try:
        font = ImageFont.truetype("arialbd.ttf", 240)
    except OSError:
        font = ImageFont.load_default()
    # Yellow rounded background pill.
    bb = draw.textbbox((0, 0), label, font=font)
    tw = bb[2] - bb[0]; th = bb[3] - bb[1]
    pad = 36
    x0, y0 = 80, 180
    try:
        draw.rounded_rectangle(
            [x0, y0, x0 + tw + pad * 2, y0 + th + pad * 2],
            radius=40, fill=(255, 232, 0, 240),
        )
    except AttributeError:
        draw.rectangle([x0, y0, x0 + tw + pad * 2, y0 + th + pad * 2],
                       fill=(255, 232, 0, 240))
    # Black numeral with thin shadow.
    draw.text((x0 + pad + 2, y0 + pad + 2), label, font=font, fill=(0, 0, 0, 180))
    draw.text((x0 + pad, y0 + pad), label, font=font, fill=(20, 20, 20, 255))
    return np.array(img)


def pick_top_videos(limit: int = TOP_N) -> list[dict]:
    """Top-N videos published in the last LOOKBACK_DAYS days with on-disk video."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.topic, Video.video_path, Video.views, Video.published_at)
            .filter(Video.published_at.isnot(None))
            .filter(Video.video_path.isnot(None))
            .all()
        )
    items = []
    for vid, topic, vp, views, pub in rows:
        if not vp or not Path(vp).exists():
            continue
        pub_dt = pub if not isinstance(pub, str) else None
        try:
            if pub_dt and pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
        except Exception:
            pub_dt = None
        if pub_dt and pub_dt < cutoff:
            continue
        items.append({"id": vid, "topic": topic or "", "path": vp,
                      "views": int(views or 0)})
    items.sort(key=lambda x: x["views"], reverse=True)
    return items[:limit]


def build_recap_video() -> str | None:
    """Render the recap MP4 on disk. Returns the path, or None if not enough material."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    tops = pick_top_videos()
    if len(tops) < 2:
        logger.info(f"weekly_recap: only {len(tops)} eligible videos in last "
                    f"{LOOKBACK_DAYS}d; skipping")
        return None

    # Lazy import — heavy.
    from moviepy.editor import (
        ImageClip, VideoFileClip, CompositeVideoClip,
        concatenate_videoclips, AudioClip,
    )

    # Intro: silent 3s. We deliberately keep the recap audio-less for the
    # intro to let the first top clip's audio pop right away — feels punchy.
    intro = (
        ImageClip(_render_intro_frame())
        .set_duration(INTRO_DUR)
        .set_audio(AudioClip(lambda t: 0.0, duration=INTRO_DUR, fps=44100))
    )

    segments = [intro]
    for i, t in enumerate(tops, 1):
        try:
            c = VideoFileClip(t["path"])
            seg_dur = min(SEGMENT_DUR, c.duration)
            c = c.subclip(0, seg_dur)
            # Resize/crop to 1080x1920 if not already (defensive).
            if (c.w, c.h) != (W, H):
                c = c.resize(height=H)
                if c.w < W:
                    c = c.resize(width=W)
                cx = c.w / 2
                c = c.crop(x1=cx - W / 2, x2=cx + W / 2, y1=0, y2=H)
            rank = ImageClip(_render_rank_overlay(i)).set_duration(seg_dur)
            segments.append(CompositeVideoClip([c, rank], size=(W, H)))
        except Exception as e:
            logger.warning(f"weekly_recap: segment {i} ({t['path']}) failed: {e}")

    if len(segments) < 2:  # only intro made it
        logger.warning("weekly_recap: no usable segments after intro; aborting")
        return None

    final = concatenate_videoclips(segments, method="compose")
    iso = datetime.now().strftime("%Y-W%V")
    out_path = OUTPUT_DIR / f"recap_{iso}.mp4"
    final.write_videofile(
        str(out_path),
        fps=24, codec="libx264", audio_codec="aac",
        preset="ultrafast", ffmpeg_params=["-crf", "23"], logger=None,
    )
    logger.info(f"weekly_recap: built {out_path} ({len(segments)-1} segments)")
    return str(out_path)


def _queue_publish_task(video_id: int, title: str, description: str,
                       tags: list[str]) -> None:
    """Create a publish Task so the normal pipeline handles upload."""
    import json as _json
    publish_task = Task(
        task_type="publish",
        video_id=video_id,
        status="pending",
        config=_json.dumps({
            "title": title,
            "description": description[:4500],
            "tags": tags[:15],
            "privacy": settings.YOUTUBE_PRIVACY_DEFAULT,
        }),
    )
    with db.get_session() as s:
        s.add(publish_task)
        s.commit()


async def build_and_publish_recap() -> dict:
    """Top-level: build the recap and queue it for publish. Returns summary."""
    summary = {"built": False, "video_id": None, "path": None}
    try:
        path = build_recap_video()
        if not path:
            return summary
        topic = f"ТОП-3 Shorts недели"
        title = "ТОП-3 САМЫХ ЗАЛИПАТЕЛЬНЫХ Shorts ЭТОЙ НЕДЕЛИ"
        description = (
            "Лучшие 3 ролика недели — собрал самые залипательные моменты.\n"
            "Подпишись, чтобы не пропустить новые подборки.\n\n"
            "#Shorts #топ #подборка #нейросети #программирование"
        )
        tags = ["топ недели", "shorts подборка", "лучшие shorts",
                "нейросети", "программирование"]
        with db.get_session() as s:
            video = Video(
                topic=topic,
                format_type="recap",
                status=VideoStatus.COMPLETED,
                video_path=path,
                generated_at=utcnow(),
            )
            s.add(video)
            s.commit()
            video_id = video.id
        _queue_publish_task(video_id, title, description, tags)
        summary.update(built=True, video_id=video_id, path=path)
        logger.info(f"weekly_recap: published task queued for video {video_id}")
    except Exception as e:
        logger.warning(f"weekly_recap: build_and_publish failed: {e}")
    return summary
