"""
Engagement Velocity Launcher (CA).

The 5-30 minute window after a Short is published is the single most
critical signal YouTube's algorithm reads to decide whether to push the
video. We layer three actions on top of the existing auto_comment +
TG-broadcast flow:

  1. Rich Telegram owner alert at T+0 with the studio link and a
     "boost now" call to manual action.
  2. Comment-count probe at T+5min and T+15min logged to
     `data/velocity_log.yaml` for a per-video viral / normal / dead
     classification (and bandit weighting downstream).
  3. Second self-reply at T+15min with a fresh follow-up question to
     extend the conversation depth (algorithm reads thread-depth).

All actions are fire-and-forget; failures never block the publish flow.
"""
from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "velocity_log.yaml"
_lock = threading.Lock()


VIRAL_COMMENTS_AT_5MIN = 5
DEAD_COMMENTS_AT_15MIN = 0


# --------------- velocity log ---------------

def _load() -> dict:
    if not LOG_PATH.exists():
        return {"videos": {}}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("videos", {})
        return d
    except Exception as e:
        logger.warning(f"velocity_launcher: load failed ({e})")
        return {"videos": {}}


def _save(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def record_probe(external_id: str, marker: str, count: int) -> None:
    """Record a probe reading. marker = 't5min'/'t15min'/'t60min'/etc."""
    if not external_id or not marker:
        return
    with _lock:
        d = _load()
        entry = d["videos"].setdefault(str(external_id), {})
        entry[marker] = int(count)
        entry["updated"] = datetime.now(timezone.utc).isoformat()
        _save(d)


def classify(external_id: str) -> str:
    """Classify a video's velocity from probe data: viral / normal / dead / pending."""
    d = _load()
    entry = (d.get("videos") or {}).get(str(external_id))
    if not entry:
        return "pending"
    t5 = int(entry.get("t5min", -1))
    t15 = int(entry.get("t15min", -1))
    if t5 >= VIRAL_COMMENTS_AT_5MIN:
        return "viral"
    if t15 == DEAD_COMMENTS_AT_15MIN and t5 == DEAD_COMMENTS_AT_15MIN:
        return "dead"
    return "normal"


# --------------- TG owner alert ---------------

def _send_owner_alert(external_id: str, topic: str) -> None:
    """Fire-and-forget Telegram owner alert with studio link + boost CTA."""
    try:
        from config import settings
        chat_id = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "") or ""
        token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or ""
        if not chat_id or not token:
            return
        url = f"https://youtu.be/{external_id}"
        studio = f"https://studio.youtube.com/video/{external_id}/comments"
        msg = (
            "🚀 *New Short live*\n\n"
            f"*Topic:* {topic[:80]}\n"
            f"*Watch:* {url}\n"
            f"*Pin first comment:* [open Studio]({studio})\n\n"
            "*BOOST WINDOW: next 30 min* — like + reply from your\n"
            "personal account, share to chats. Velocity matters here."
        )
        import urllib.parse
        import urllib.request
        body = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": msg,
            "parse_mode": "Markdown",
            "disable_web_page_preview": "true",
        }).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
        logger.info(f"velocity: TG owner alert dispatched for {external_id}")
    except Exception as e:
        logger.debug(f"velocity: TG owner alert skipped ({e})")


# --------------- comment count probe ---------------

def _count_comments(external_id: str) -> int:
    """Query YouTube for comment count. Returns -1 on failure."""
    try:
        from core.youtube_publisher import youtube_publisher
        svc = youtube_publisher._get_service()
        resp = svc.videos().list(
            part="statistics", id=external_id, maxResults=1,
        ).execute()
        items = resp.get("items") or []
        if not items:
            return -1
        stats = items[0].get("statistics") or {}
        return int(stats.get("commentCount", 0))
    except Exception as e:
        logger.debug(f"velocity: comment count probe failed ({e})")
        return -1


# --------------- second self-reply ---------------

_FOLLOWUP_QUESTIONS = [
    "А кто из вас уже пробовал это в работе? Поделитесь результатом 👇",
    "А у вас есть свой подход — в чём он отличается?",
    "Кто согласен / не согласен? Объясните в комментариях.",
    "Что бы вы изменили в этом подходе? Пишите варианты.",
    "А какие ещё ловушки вы видели в этой теме?",
]


async def _t15_second_reply(parent_id: str | None, external_id: str) -> None:
    if not parent_id:
        return
    try:
        import random
        from core.youtube_publisher import youtube_publisher
        text = random.choice(_FOLLOWUP_QUESTIONS)
        rid = await asyncio.to_thread(youtube_publisher.post_reply, parent_id, text)
        if rid:
            logger.info(
                f"velocity: T+15 follow-up reply posted on {external_id}: {text[:60]}"
            )
    except Exception as e:
        logger.debug(f"velocity: T+15 reply skipped ({e})")


# --------------- main entrypoint ---------------

async def _probe_at(external_id: str, delay_s: int, marker: str) -> None:
    try:
        await asyncio.sleep(max(0, delay_s))
        n = await asyncio.to_thread(_count_comments, external_id)
        if n >= 0:
            record_probe(external_id, marker, n)
            logger.info(
                f"velocity: {external_id} {marker} -> {n} comments "
                f"(class={classify(external_id)})"
            )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.debug(f"velocity: probe {marker} failed ({e})")


async def launch(
    external_id: str, topic: str, *,
    cta_comment_id: str | None = None,
    t5_delay_s: int = 300,
    t15_delay_s: int = 900,
) -> None:
    """Spin up the velocity-launcher tasks. Fire-and-forget.

    Safe to call from inside the pipeline immediately after publish — none
    of these tasks block; failures are logged at debug level.
    """
    if not external_id:
        return
    _send_owner_alert(external_id, topic or "")
    try:
        asyncio.create_task(_probe_at(external_id, t5_delay_s, "t5min"))
        asyncio.create_task(_probe_at(external_id, t15_delay_s, "t15min"))
        if cta_comment_id:
            asyncio.create_task(_t15_second_reply(cta_comment_id, external_id))
    except RuntimeError:
        # No running event loop (sync caller). Probes simply skipped.
        logger.debug("velocity: no event loop; probes skipped")
