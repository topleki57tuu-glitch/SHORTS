"""
Cross-platform repost export (CI).

Full TikTok / Instagram Reels APIs require business accounts, OAuth
dances and per-platform approval — too heavy for what's mostly a free
upside. Instead we generate a **ready-to-upload bundle** per published
video, dropped into `data/cross_post/<YYYY-MM-DD>/<video_id>/`:

  * `video.mp4`     — symlink (or copy) of the rendered Short.
  * `tiktok.txt`    — caption optimized for TikTok (hashtags, ≤2200 chars).
  * `reels.txt`     — caption optimized for IG Reels (≤2200, fewer tags).
  * `meta.json`     — machine-readable manifest (title, tags, source URL).

Owner can then manually upload from mobile / desktop in <60s — three
platforms for the price of one render. Telegram notification fires when
the bundle is ready.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
EXPORT_ROOT = _ROOT / "data" / "cross_post"


_TIKTOK_HASHTAGS_DEFAULT = (
    "#fyp", "#foryou", "#foryoupage", "#shorts",
)
_IG_HASHTAGS_DEFAULT = (
    "#reels", "#explore", "#viral",
)


def _slugify(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^a-z0-9а-яё\-]", "", s)
    return s[:60]


def _topic_hashtags(topic: str, max_n: int = 5) -> list[str]:
    """Cheap topic→hashtag heuristic: pull stand-alone words ≥4 chars."""
    if not topic:
        return []
    words = re.findall(r"[\wа-яё]+", topic.lower(), flags=re.UNICODE)
    seen: set[str] = set()
    out: list[str] = []
    for w in words:
        if len(w) < 4 or w in seen:
            continue
        seen.add(w)
        out.append(f"#{w}")
        if len(out) >= max_n:
            break
    return out


def build_captions(*, title: str, topic: str, description: str = "") -> dict:
    """Return {'tiktok': ..., 'reels': ...} caption strings."""
    title = (title or "").strip()
    # Strip our YT-Shorts boilerplate.
    title_clean = re.sub(r"#shorts\b", "", title, flags=re.I).strip()
    topic_tags = _topic_hashtags(topic, max_n=6)

    tiktok = (
        f"{title_clean}\n\n"
        + " ".join(list(_TIKTOK_HASHTAGS_DEFAULT) + topic_tags)
    ).strip()[:2200]

    reels = (
        f"{title_clean}\n\n"
        + (description.strip()[:500] + "\n\n" if description else "")
        + " ".join(list(_IG_HASHTAGS_DEFAULT) + topic_tags[:4])
    ).strip()[:2200]

    return {"tiktok": tiktok, "reels": reels}


def export(
    *, video_id: int, video_path: str,
    title: str, topic: str, description: str = "",
    youtube_url: str | None = None,
) -> Path | None:
    """Create the cross-post bundle. Returns the bundle directory or None."""
    if not video_path or not Path(video_path).exists():
        logger.debug(f"cross_post: source mp4 missing for video {video_id}")
        return None
    date = datetime.utcnow().strftime("%Y-%m-%d")
    folder = EXPORT_ROOT / date / f"{video_id}-{_slugify(title)}"
    folder.mkdir(parents=True, exist_ok=True)
    target_mp4 = folder / "video.mp4"
    try:
        # On Windows symlinks need admin; just copy.
        shutil.copy2(video_path, target_mp4)
    except Exception as e:
        logger.warning(f"cross_post: copy failed ({e})")
        return None
    captions = build_captions(
        title=title, topic=topic, description=description,
    )
    try:
        (folder / "tiktok.txt").write_text(captions["tiktok"], encoding="utf-8")
        (folder / "reels.txt").write_text(captions["reels"], encoding="utf-8")
        meta = {
            "video_id": int(video_id),
            "title": title,
            "topic": topic,
            "youtube_url": youtube_url,
            "exported_at": datetime.utcnow().isoformat(),
        }
        (folder / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    except Exception as e:
        logger.warning(f"cross_post: caption write failed ({e})")
    logger.info(f"cross_post: bundle ready at {folder}")
    _notify_owner(folder, title)
    return folder


def _notify_owner(folder: Path, title: str) -> None:
    """Fire-and-forget Telegram ping to the owner so they know to upload."""
    try:
        from config import settings
        chat_id = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or ""
        token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or ""
        if not chat_id or not token:
            return
        msg = (
            f"📤 Cross-post bundle ready\n\n"
            f"*Title:* {title[:80]}\n"
            f"*Folder:* `{folder}`\n\n"
            f"Captions ready in `tiktok.txt` and `reels.txt`."
        )
        import urllib.parse
        import urllib.request
        body = urllib.parse.urlencode({
            "chat_id": chat_id, "text": msg, "parse_mode": "Markdown",
        }).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception as e:
        logger.debug(f"cross_post: TG ping skipped ({e})")
