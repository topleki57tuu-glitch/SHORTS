"""
News-jacking topic source.

YouTube Shorts boost newsworthy content disproportionately within the
first 6-24h of a story breaking. This module pulls fresh items from a
small set of RSS feeds + Hacker News, scores them for niche fit and
recency, and emits topic configs in the same shape as the YAML queue —
so the scheduler picks them up via the same `_vetted` pipeline.

Sources (configured via NEWS_FEEDS env, comma-separated):
  • RSS feeds (any standard RSS 2.0 / Atom):
      https://techcrunch.com/category/artificial-intelligence/feed/
      https://www.theverge.com/rss/index.xml
      https://feeds.arstechnica.com/arstechnica/index
  • Hacker News top stories (built-in, no config):
      https://hacker-news.firebaseio.com/v0/topstories.json

Every fetch result is deduped against `data/news_seen.yaml` so the same
story isn't re-pitched on subsequent ticks. Items older than
NEWS_MAX_AGE_HOURS are skipped.
"""
from __future__ import annotations

import time
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable

import requests
import yaml

from config import settings
from core.logger import logger


SEEN_PATH = Path(__file__).resolve().parent.parent / "data" / "news_seen.yaml"
HN_TOP_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{id}.json"
DEFAULT_FEEDS = (
    # Russian AI/ML hubs on Habr + 3DNews — RU titles + RU articles.
    "https://habr.com/ru/rss/hub/artificial_intelligence/articles/,"
    "https://habr.com/ru/rss/hub/machine_learning/articles/,"
    "https://3dnews.ru/news/rss/"
)
TIMEOUT = 8


# --------------- seen cache ---------------

def _load_seen() -> dict:
    if not SEEN_PATH.exists():
        return {"items": {}}
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("items", {})
        return data
    except Exception:
        return {"items": {}}


def _save_seen(data: dict) -> None:
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _prune_seen(data: dict, keep_days: int = 30) -> None:
    cutoff = time.time() - keep_days * 86400
    items = data.get("items", {})
    fresh = {k: v for k, v in items.items() if v.get("ts", 0) >= cutoff}
    data["items"] = fresh


def mark_used(item_id: str) -> None:
    """Persist that we've already pitched this story so it won't repeat."""
    if not item_id:
        return
    data = _load_seen()
    data["items"][item_id] = {"ts": time.time()}
    _save_seen(data)


# --------------- niche scoring ---------------

def _niche_keywords() -> list[str]:
    raw = (getattr(settings, "NICHE_KEYWORDS", "") or "").strip().lower()
    return [k.strip() for k in raw.split(",") if k.strip()] if raw else []


def _score(title: str, hours_old: float) -> float:
    """Higher score = better candidate. Niche match dominates; recency boosts."""
    if not title:
        return 0.0
    text = title.lower()
    kws = _niche_keywords()
    niche_hits = sum(1 for k in kws if k in text) if kws else 0
    # Without configured niche, treat everything as a soft pass.
    base = float(niche_hits) if kws else 0.5
    # Recency curve: 0h -> 1.0, 6h -> ~0.8, 23h -> ~0.05, beyond -> 0.
    if hours_old >= 24:
        return 0.0
    if hours_old <= 0:
        recency = 1.0
    else:
        recency = max(0.0, 1.0 - hours_old / 24.0)
    return base * recency


# --------------- fetchers ---------------

def _fetch_rss(url: str) -> list[dict]:
    """Return a list of {id,title,published_ts,source} from an RSS/Atom feed."""
    try:
        r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "ai-shorts-news/1.0"})
        r.raise_for_status()
    except Exception as e:
        logger.debug(f"news_source: fetch {url} failed ({e})")
        return []
    try:
        root = ET.fromstring(r.text)
    except Exception as e:
        logger.debug(f"news_source: parse {url} failed ({e})")
        return []

    items: list[dict] = []
    # RSS 2.0: <channel><item><title/><pubDate/><link/>
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate") or ""
        ts = _parse_date(pub)
        if title and link:
            items.append({"id": link, "title": title, "ts": ts, "source": url})
    # Atom: <entry><title/><published/><link href=.../>
    if not items:
        ns = "{http://www.w3.org/2005/Atom}"
        for it in root.iter(f"{ns}entry"):
            title = (it.findtext(f"{ns}title") or "").strip()
            link_el = it.find(f"{ns}link")
            link = link_el.get("href", "") if link_el is not None else ""
            pub = it.findtext(f"{ns}published") or it.findtext(f"{ns}updated") or ""
            ts = _parse_date(pub)
            if title and link:
                items.append({"id": link, "title": title, "ts": ts, "source": url})
    return items


def _parse_date(s: str) -> float:
    if not s:
        return 0.0
    try:
        dt = parsedate_to_datetime(s)
    except Exception:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _fetch_hn(limit: int = 30) -> list[dict]:
    try:
        r = requests.get(HN_TOP_URL, timeout=TIMEOUT)
        r.raise_for_status()
        ids = (r.json() or [])[:limit]
    except Exception as e:
        logger.debug(f"news_source: HN top failed ({e})")
        return []
    out: list[dict] = []
    for hid in ids:
        try:
            r = requests.get(HN_ITEM_URL.format(id=hid), timeout=TIMEOUT)
            it = r.json() or {}
            title = (it.get("title") or "").strip()
            if not title or it.get("dead") or it.get("deleted"):
                continue
            ts = float(it.get("time") or 0.0)
            link = it.get("url") or f"https://news.ycombinator.com/item?id={hid}"
            out.append({"id": link, "title": title, "ts": ts, "source": "hn"})
        except Exception:
            continue
    return out


# --------------- public API ---------------

def fetch_news_topics(*, top_k: int = 5) -> list[dict]:
    """Return up to `top_k` newsworthy topic configs, niche- and recency-ranked.

    Each topic dict matches the queue config shape:
        {topic, format_type, hook_style, content_type, cta_type, _news_id}
    `_news_id` is used by `mark_used()` once the topic is committed.
    Already-seen and stale items are filtered out.
    """
    if not getattr(settings, "NEWS_JACKING_ENABLED", True):
        return []
    feeds_raw = getattr(settings, "NEWS_FEEDS", "") or DEFAULT_FEEDS
    feeds = [u.strip() for u in feeds_raw.split(",") if u.strip()]
    max_age_h = float(getattr(settings, "NEWS_MAX_AGE_HOURS", 24) or 24)

    raw: list[dict] = []
    for url in feeds:
        raw.extend(_fetch_rss(url))
    if getattr(settings, "NEWS_HN_ENABLED", True):
        raw.extend(_fetch_hn(limit=int(getattr(settings, "NEWS_HN_LIMIT", 25) or 25)))

    # Dedupe across feeds: Habr serves the same article in multiple hubs
    # (AI + ML + GPT) so we'd otherwise count the same item N times.
    # Key by the URL path (strip query/fragment) AND the lowercased title
    # in case the same article has different tracking params per hub.
    seen_keys: set[str] = set()
    deduped: list[dict] = []
    for it in raw:
        url_key = (it.get("id") or "").split("?", 1)[0].rstrip("/")
        title_key = " ".join((it.get("title") or "").lower().split())
        key = (url_key, title_key)
        if key[0] in seen_keys or title_key in seen_keys:
            continue
        seen_keys.add(url_key)
        seen_keys.add(title_key)
        deduped.append(it)
    raw = deduped

    seen = _load_seen()
    _prune_seen(seen)
    seen_ids = set(seen.get("items", {}).keys())

    now = time.time()
    candidates: list[tuple[float, dict]] = []
    for it in raw:
        if it["id"] in seen_ids:
            continue
        if it["ts"] <= 0:
            continue
        hours_old = (now - it["ts"]) / 3600.0
        if hours_old > max_age_h:
            continue
        score = _score(it["title"], hours_old)
        if score <= 0:
            continue
        candidates.append((score, {**it, "hours_old": round(hours_old, 1)}))

    candidates.sort(key=lambda x: x[0], reverse=True)
    out: list[dict] = []
    for score, it in candidates[:top_k]:
        out.append({
            "topic": _polish_title(it["title"]),
            "format_type": "educational",
            "hook_style": "shocking",
            "content_type": "news",
            "cta_type": "follow",
            "_news_id": it["id"],
            "_news_score": round(score, 2),
            "_news_age_h": it["hours_old"],
        })
    if out:
        logger.info(f"news_source: surfaced {len(out)} candidates "
                    f"(top score={candidates[0][0]:.2f})")
    return out


def _polish_title(title: str) -> str:
    """Trim trailing source ascription / brackets that read awkwardly aloud."""
    t = re.sub(r"\s*[\[\(][^\]\)]{0,40}[\]\)]\s*$", "", title).strip()
    t = re.sub(r"\s+\|\s+[A-Za-z. ]+$", "", t).strip()
    return t[:200]


def consume() -> dict | None:
    """Pop the highest-scored fresh news topic, mark it as used."""
    items = fetch_news_topics(top_k=1)
    if not items:
        return None
    item = items[0]
    nid = item.pop("_news_id", "")
    if nid:
        mark_used(nid)
    return item
