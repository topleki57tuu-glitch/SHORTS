"""
Cross-post a freshly published YouTube Short to a Telegram channel.

Why: Telegram is closer to RU dev audience than VK; subscribers there have
much higher conversion to YouTube subscribers (warm traffic).

Setup:
  1. Talk to @BotFather → /newbot → save token.
  2. Add the bot as Administrator to your channel (with "Post messages" permission).
  3. Set in `.env`:
        TELEGRAM_BOT_TOKEN=123456:ABC-DEF...
        TELEGRAM_CHANNEL_ID=@aidevshorts        # or numeric -1001234567890

Usage:
    from core.telegram_cross_post import post_video
    post_video(youtube_id="dQw4w9WgXcQ", title="...", description="...")
"""

from __future__ import annotations

import requests

from config import settings
from core.logger import logger


_TG_API = "https://api.telegram.org/bot{token}/{method}"
_MAX_CAPTION = 1024  # Telegram limit


def _enabled() -> bool:
    # Master kill-switch: if TELEGRAM_CROSS_POST_ENABLED=0/false in .env, skip silently.
    flag = str(getattr(settings, "TELEGRAM_CROSS_POST_ENABLED", "1")).strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return bool(
        getattr(settings, "TELEGRAM_BOT_TOKEN", "")
        and getattr(settings, "TELEGRAM_CHANNEL_ID", "")
    )


def _lead_magnet_line() -> str:
    """Optional CTA line pointing the reader to a free lead-magnet
    (promptpack / Telegram channel). This is the highest-leverage
    monetization primitive for an AI niche — a free guide converts
    8-15× higher than a raw "subscribe" CTA.

    Reuses the existing settings that the YT description block
    already uses (DRY):

        TELEGRAM_LEAD_MAGNET_RU="🎁 Промпты бесплатно: "
        TELEGRAM_CHANNEL_URL="https://t.me/your_channel"

    Both must be set for the line to render; otherwise we silently
    omit it and the caption is unchanged.
    """
    text = (getattr(settings, "TELEGRAM_LEAD_MAGNET_RU", "") or "").strip()
    url = (getattr(settings, "TELEGRAM_CHANNEL_URL", "") or "").strip()
    if not (text and url):
        return ""
    # Single blank line separator — keeps the caption compact while
    # still visually distinguishing the magnet from the watch-link.
    return f"\n\n{text}{url}"


def _format_caption(title: str, youtube_id: str, hashtags: list[str] | None = None) -> str:
    url = f"https://youtube.com/shorts/{youtube_id}"
    tags = ""
    if hashtags:
        # Strip # if present, dedupe, keep first 5.
        clean = []
        seen = set()
        for h in hashtags:
            t = (h or "").lstrip("#").strip()
            if t and t.lower() not in seen:
                clean.append(t)
                seen.add(t.lower())
            if len(clean) >= 5:
                break
        if clean:
            tags = "\n\n" + " ".join(f"#{t}" for t in clean)

    magnet = _lead_magnet_line()

    caption = (
        f"🎬 <b>{title}</b>\n\n"
        f"▶️ Смотреть: {url}"
        f"{magnet}\n\n"
        f"🔔 Подписывайся, чтобы не пропустить новые ролики."
        f"{tags}"
    )
    # Hard truncate at the Telegram limit, but trim from the *tags*
    # end first so the magnet line (revenue-critical) survives.
    if len(caption) <= _MAX_CAPTION:
        return caption
    overshoot = len(caption) - _MAX_CAPTION
    if tags and overshoot <= len(tags):
        return caption[: -overshoot]
    return caption[:_MAX_CAPTION]


def post_video(
    youtube_id: str,
    title: str,
    description: str = "",
    hashtags: list[str] | None = None,
) -> str | None:
    """Post a link card to the configured Telegram channel.

    Returns Telegram message_id (str) on success, None on failure.
    """
    if not _enabled():
        logger.debug("telegram_cross_post: not configured (TELEGRAM_BOT_TOKEN/CHANNEL_ID empty)")
        return None

    token = settings.TELEGRAM_BOT_TOKEN
    chat_id = settings.TELEGRAM_CHANNEL_ID

    caption = _format_caption(title, youtube_id, hashtags)
    url = _TG_API.format(token=token, method="sendMessage")
    payload = {
        "chat_id": chat_id,
        "text": caption,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,  # we WANT the YT preview card
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code != 200:
            logger.warning(f"telegram_cross_post: HTTP {r.status_code} {r.text[:200]}")
            return None
        data = r.json()
        if not data.get("ok"):
            logger.warning(f"telegram_cross_post: API error {data}")
            return None
        msg_id = str(data.get("result", {}).get("message_id") or "")
        logger.info(f"telegram_cross_post: posted to {chat_id} (msg_id={msg_id})")
        return msg_id
    except requests.exceptions.ConnectionError as e:
        # Common when split-tunnel/firewall blocks api.telegram.org.
        # Don't spam WARNING — log once at DEBUG.
        logger.debug(f"telegram_cross_post: unreachable ({e})")
        return None
    except Exception as e:
        logger.warning(f"telegram_cross_post: failed ({e})")
        return None


def status() -> dict:
    """For dashboard: is it set up?"""
    return {
        "enabled": _enabled(),
        "channel_id": getattr(settings, "TELEGRAM_CHANNEL_ID", "") or None,
        "token_set": bool(getattr(settings, "TELEGRAM_BOT_TOKEN", "")),
    }
