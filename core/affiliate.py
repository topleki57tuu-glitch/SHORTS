"""
Affiliate / referral link injector.

Picks 1-2 products whose keywords match the topic+script and formats a
description block with UTM-tagged URLs so each affiliate platform's dashboard
shows clicks per video.

Config: `data/affiliate.yaml`. Disabled products are ignored.
"""

from __future__ import annotations
import threading
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

import yaml

from core.logger import logger


CONFIG_PATH = Path(__file__).resolve().parent.parent / "data" / "affiliate.yaml"
_cache_lock = threading.Lock()
_cache = {"mtime": 0, "data": None}


def _load() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        mt = CONFIG_PATH.stat().st_mtime
        with _cache_lock:
            if _cache["data"] is not None and _cache["mtime"] == mt:
                return _cache["data"]
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        with _cache_lock:
            _cache["data"] = data
            _cache["mtime"] = mt
        return data
    except Exception as e:
        logger.warning(f"affiliate config load failed: {e}")
        return {}


def _add_utm(url: str, video_id: int | None) -> str:
    """Append UTM params so each platform's dashboard knows the source."""
    try:
        u = urlparse(url)
        q = dict(parse_qsl(u.query))
        q.setdefault("utm_source", "youtube")
        q.setdefault("utm_medium", "shorts")
        if video_id is not None:
            q["utm_campaign"] = f"v{video_id}"
        return urlunparse(u._replace(query=urlencode(q)))
    except Exception:
        return url


def pick_for(topic: str, script: str = "", limit: int = 2) -> list[dict]:
    """Return enabled products best matching the topic/script."""
    data = _load()
    products = [p for p in (data.get("products") or []) if p.get("enabled")]
    if not products:
        return []
    text = (topic + " " + (script or "")).lower()
    scored = []
    for p in products:
        kws = [k.lower() for k in (p.get("keywords") or [])]
        score = sum(1 for k in kws if k and k in text)
        if score > 0:
            scored.append((score, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        # Fallback: rotate any enabled product so we always have at least one ad.
        return products[:1]
    return [p for _, p in scored[:limit]]


def format_block(products: list[dict], video_id: int | None = None,
                 lang: str = "ru") -> str:
    """Format the description block. Empty string if nothing to inject."""
    if not products:
        return ""
    cfg = _load()
    header = cfg.get(f"header_{lang}") or cfg.get("header_ru") or "🛠 Tools:"
    footer = cfg.get(f"footer_{lang}") or cfg.get("footer_ru") or ""
    lines = ["", header]
    for p in products:
        name = p.get("name", "?")
        pitch = p.get(f"pitch_{lang}") or p.get("pitch_ru", "")
        url = _add_utm(p.get("url", ""), video_id)
        if not url or "YOUR_REF" in url:
            continue  # not configured yet
        if pitch:
            lines.append(f"• {name} — {pitch}: {url}")
        else:
            lines.append(f"• {name}: {url}")
    if footer:
        lines.append(f"  {footer}")
    if len(lines) <= 2:
        return ""
    return "\n".join(lines)


def list_setup() -> list[dict]:
    """For dashboard / setup page: which products are configured vs todo."""
    data = _load()
    out = []
    for p in (data.get("products") or []):
        url = p.get("url", "")
        configured = bool(p.get("enabled")) and "YOUR_REF" not in url
        out.append({
            "id": p.get("id"),
            "name": p.get("name"),
            "configured": configured,
            "signup_url": p.get("signup_url", ""),
        })
    return out
