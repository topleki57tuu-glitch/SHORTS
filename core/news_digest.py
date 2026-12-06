"""
Daily AI-news digest poster.

Pulls fresh items from `core.news_source` once a day and posts a curated
top-N digest into the configured Telegram channel. Keeps its own seen-set
so the same items aren't reposted, but importantly does NOT touch the
news-jacking dedupe — items that became digest content can still drive a
short later (with an attribution).

Why this matters: keeps the channel actively populated even on days when
the pipeline produces no Shorts (e.g. quota throttled), and gives readers
a reason to keep notifications on.

Storage: `data/news_digest_seen.yaml` (separate from `news_seen.yaml`
which is owned by `news_source`).
"""
from __future__ import annotations

import time
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


SEEN_PATH = Path(__file__).resolve().parent.parent / "data" / "news_digest_seen.yaml"
TG_API = "https://api.telegram.org/bot{token}/sendMessage"


def _load_seen() -> dict:
    if not SEEN_PATH.exists():
        return {"items": {}, "digests_sent": 0, "last_sent_ts": None}
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("items", {})
        data.setdefault("digests_sent", 0)
        return data
    except Exception:
        return {"items": {}, "digests_sent": 0, "last_sent_ts": None}


def _save_seen(data: dict) -> None:
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _prune(data: dict, keep_days: int = 14) -> None:
    cutoff = time.time() - keep_days * 86400
    items = data.get("items", {})
    data["items"] = {k: v for k, v in items.items() if v.get("ts", 0) >= cutoff}


def _format(items: list[dict]) -> str:
    """Render a compact HTML digest. Telegram caption limit is 4096 chars
    for sendMessage; we stay well under by capping at 5 items."""
    lines = ["📡 <b>AI/Dev новости дня</b>", ""]
    for i, it in enumerate(items, 1):
        title = (it.get("topic") or "").strip()
        url = (it.get("_news_id") or "").strip()
        age = it.get("_news_age_h")
        age_part = f"  · {int(age)}ч назад" if isinstance(age, (int, float)) else ""
        # Title is plain text; URL goes as separate clickable line so the
        # Telegram preview targets the actual story.
        lines.append(f"<b>{i}.</b> {title}{age_part}")
        if url:
            lines.append(f"   {url}")
        lines.append("")
    lines.append("👉 Полные разборы — на канале")
    return "\n".join(lines)


def _post_to_channel(text: str) -> bool:
    """Send the digest message to TELEGRAM_CHANNEL_ID. Returns True on success."""
    import requests
    token = (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    chan = (getattr(settings, "TELEGRAM_CHANNEL_ID", "") or "").strip()
    if not (token and chan):
        logger.debug("news_digest: token/channel not configured")
        return False
    try:
        r = requests.post(
            TG_API.format(token=token),
            json={
                "chat_id": chan,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
            timeout=15,
        )
        if r.status_code != 200:
            logger.warning(f"news_digest: HTTP {r.status_code} {r.text[:200]}")
            return False
        if not (r.json() or {}).get("ok"):
            logger.warning(f"news_digest: API error {r.text[:200]}")
            return False
        return True
    except Exception as e:
        logger.debug(f"news_digest: post failed ({e})")
        return False


def post_daily_digest(top_k: int = 5) -> dict:
    """Compose and post today's digest. Idempotent across same items.

    Returns: {"posted": bool, "items": int, "skipped_seen": int}.
    """
    if not bool(getattr(settings, "NEWS_DIGEST_ENABLED", True)):
        return {"posted": False, "items": 0, "skipped_seen": 0, "reason": "disabled"}

    from core.news_source import fetch_news_topics  # lazy import (network)
    candidates = fetch_news_topics(top_k=top_k * 3)
    if not candidates:
        logger.info("news_digest: no candidates available")
        return {"posted": False, "items": 0, "skipped_seen": 0}

    seen = _load_seen()
    _prune(seen)
    seen_ids = set(seen.get("items", {}).keys())

    fresh: list[dict] = []
    skipped = 0
    for c in candidates:
        nid = c.get("_news_id") or ""
        if not nid:
            continue
        if nid in seen_ids:
            skipped += 1
            continue
        fresh.append(c)
        if len(fresh) >= top_k:
            break

    if not fresh:
        logger.info(f"news_digest: nothing new ({skipped} already seen)")
        return {"posted": False, "items": 0, "skipped_seen": skipped}

    text = _format(fresh)
    ok = _post_to_channel(text)
    if not ok:
        return {"posted": False, "items": len(fresh), "skipped_seen": skipped}

    # Mark these items as digest-seen.
    for c in fresh:
        nid = c.get("_news_id") or ""
        if nid:
            seen["items"][nid] = {"ts": time.time()}
    seen["digests_sent"] = int(seen.get("digests_sent", 0) or 0) + 1
    seen["last_sent_ts"] = int(time.time())
    _save_seen(seen)

    logger.info(f"news_digest: posted {len(fresh)} items (skipped {skipped} seen)")
    return {"posted": True, "items": len(fresh), "skipped_seen": skipped}
