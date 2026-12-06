"""
Membership / Patreon / Boosty outro CTA injector (FD).

Rotates a configurable list of "support the channel" CTAs into the LAST
line of the script and the LAST 2 seconds of the description. Picks the
CTA via a tiny bandit (epsilon-greedy on sub-rate or click-through where
available; uniform random fallback).

Why only the last line and not the visual overlay: TikTok-style Shorts
have a hard 2-second tail before the loop kicks in — pasting a CTA
overlay there competes with `replay_bait` and `next_video_teaser`. Audio
CTA in the final TTS sentence converts better than a visual flash that
viewers swipe past.

Config:
  - `OUTRO_CTA_ENABLED` (bool)
  - `OUTRO_CTA_PROVIDERS` (list[str]): subset of {"membership","patreon",
    "boosty","ko-fi","telegram"}.
  - URL settings: `PATREON_URL`, `BOOSTY_URL`, `KOFI_URL`,
    `MEMBERSHIP_JOIN_URL`, `TELEGRAM_CHANNEL_URL` (reuse from FE).
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/outro_cta_log.yaml")

# (provider_id, ru_template, en_template, url_attr)
PROVIDERS = {
    "membership": (
        "Жми «Спонсировать» под видео — спасибо за поддержку!",
        "Hit Join below the video — thanks for the support.",
        "MEMBERSHIP_JOIN_URL",
    ),
    "patreon": (
        "Бонусные ролики и закрытый чат — на Patreon: {url}",
        "Bonus videos and a private chat on Patreon: {url}",
        "PATREON_URL",
    ),
    "boosty": (
        "Поддержи канал на Boosty — там бонусные разборы: {url}",
        "Support the channel on Boosty — bonus deep-dives there: {url}",
        "BOOSTY_URL",
    ),
    "ko-fi": (
        "Один кофе = один новый ролик: {url}",
        "One coffee = one new video: {url}",
        "KOFI_URL",
    ),
    "telegram": (
        "Промпты и шаблоны — в Telegram-канале: {url}",
        "All prompts in my Telegram channel: {url}",
        "TELEGRAM_CHANNEL_URL",
    ),
}


def _enabled_providers() -> list[str]:
    """Return providers that are both whitelisted AND have a URL configured."""
    requested = getattr(settings, "OUTRO_CTA_PROVIDERS", ["telegram"])
    if not requested:
        return []
    out: list[str] = []
    for pid in requested:
        if pid not in PROVIDERS:
            continue
        _, _, url_attr = PROVIDERS[pid]
        if pid == "membership":
            # Membership doesn't strictly need a URL (button is built-in).
            out.append(pid)
            continue
        if (getattr(settings, url_attr, "") or "").strip():
            out.append(pid)
    return out


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"impressions": {}}
    try:
        return yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {"impressions": {}}
    except Exception:
        return {"impressions": {}}


def _save_log(data: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def pick_provider(*, epsilon: float = 0.2) -> str | None:
    """Pick a CTA provider via epsilon-greedy on logged impressions."""
    enabled = _enabled_providers()
    if not enabled:
        return None
    log = _load_log().get("impressions", {})
    if random.random() < epsilon or not log:
        return random.choice(enabled)
    # Greedy on CTR (clicks / impressions) where logged; default 0.
    def _ctr(pid: str) -> float:
        r = log.get(pid) or {}
        imp = max(1, int(r.get("impressions", 0) or 0))
        clk = int(r.get("clicks", 0) or 0)
        return clk / imp
    return max(enabled, key=_ctr)


def render(provider: str, lang: str = "ru") -> str | None:
    """Render the CTA text for a given provider."""
    if provider not in PROVIDERS:
        return None
    ru, en, url_attr = PROVIDERS[provider]
    template = ru if lang.startswith("ru") else en
    if "{url}" in template:
        url = (getattr(settings, url_attr, "") or "").strip()
        if not url:
            return None
        template = template.format(url=url)
    return template


def record_impression(provider: str) -> None:
    log = _load_log()
    bucket = log.setdefault("impressions", {}).setdefault(provider, {
        "impressions": 0, "clicks": 0,
    })
    bucket["impressions"] = int(bucket.get("impressions", 0) or 0) + 1
    bucket["last_seen"] = datetime.now(timezone.utc).isoformat()
    _save_log(log)


def record_click(provider: str) -> None:
    log = _load_log()
    bucket = log.setdefault("impressions", {}).setdefault(provider, {
        "impressions": 0, "clicks": 0,
    })
    bucket["clicks"] = int(bucket.get("clicks", 0) or 0) + 1
    _save_log(log)


def build_outro(lang: str = "ru") -> dict | None:
    """Return {"provider", "text"} or None if disabled / no providers."""
    if not getattr(settings, "OUTRO_CTA_ENABLED", True):
        return None
    provider = pick_provider(epsilon=getattr(settings, "OUTRO_CTA_EPSILON", 0.2))
    if not provider:
        return None
    text = render(provider, lang=lang)
    if not text:
        return None
    record_impression(provider)
    logger.info(f"outro_cta: picked provider={provider}")
    return {"provider": provider, "text": text}


__all__ = ["build_outro", "pick_provider", "render", "record_click"]
