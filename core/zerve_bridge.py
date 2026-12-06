"""
Optional Zerve Bridge client — cross-channel research-fact cache.

When ``settings.ZERVE_BRIDGE_URL`` is configured, ``research.gather_for_topic``
consults this client before running its own Wikipedia + RSS + LLM-summarize
pipeline. A warm hit from a sister channel saves ~3-5s of network + an LLM
round-trip. On a miss the local pipeline runs as usual, then ``ingest()``
pushes the freshly-distilled facts back so future generations can reuse
them.

Design rules:
  * **Soft-fail by default.** Any network error, 5xx, or timeout returns
    ``None`` (lookup) or no-op (ingest). The local research pipeline is
    always authoritative — Zerve is a *cache*, never a *source of truth*.
  * **Disabled when URL empty.** Lets us ship the integration in code
    without forcing every channel to run a bridge.
  * **Stateless.** Module-level helpers; no global session. Channels
    that fork the codebase set their own ``ZERVE_BRIDGE_CHANNEL_ID`` so
    the bridge can attribute facts back to contributors.

Public API:
  * :func:`is_enabled`   — bool, True iff a non-empty bridge URL is set.
  * :func:`lookup`       — return cached ``{facts, sources}`` or ``None``.
  * :func:`ingest`       — fire-and-forget POST of fresh facts.
"""
from __future__ import annotations

from typing import Optional

import requests

from config import settings
from core.logger import logger


def _base_url() -> str:
    return str(getattr(settings, "ZERVE_BRIDGE_URL", "") or "").rstrip("/")


def _headers() -> dict:
    h = {"Accept": "application/json", "Content-Type": "application/json"}
    tok = str(getattr(settings, "ZERVE_BRIDGE_TOKEN", "") or "")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def is_enabled() -> bool:
    """True when a non-empty Zerve Bridge URL is configured."""
    return bool(_base_url())


def lookup(topic: str) -> Optional[dict]:
    """Try to read a warm fact bundle from the bridge.

    Returns ``{"facts": [...], "sources": [...], "age_s": int}`` on a
    fresh, non-thin hit, else ``None``. Never raises — any network /
    HTTP / parse error is logged at debug level and converted to None
    so the calling research pipeline falls through cleanly.
    """
    if not is_enabled():
        return None
    base = _base_url()
    timeout = float(getattr(settings, "ZERVE_BRIDGE_TIMEOUT_S", 4.0))
    min_facts = int(getattr(settings, "ZERVE_BRIDGE_MIN_FACTS", 3))
    max_age = int(getattr(settings, "ZERVE_BRIDGE_MAX_AGE_S", 7 * 24 * 3600))
    try:
        r = requests.get(
            f"{base}/facts/lookup",
            params={
                "topic": topic, "min_facts": min_facts, "max_age_s": max_age,
            },
            headers=_headers(), timeout=timeout,
        )
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            logger.debug(
                f"zerve_bridge: lookup non-200 ({r.status_code}) for "
                f"topic={topic!r}"
            )
            return None
        data = r.json() or {}
        facts = list(data.get("facts") or [])
        sources = list(data.get("sources") or [])
        if len(facts) < min_facts:
            return None
        logger.info(
            f"zerve_bridge: HIT topic={topic!r} "
            f"facts={len(facts)} age={data.get('age_s', '?')}s "
            f"channels={data.get('channels') or []}"
        )
        return {
            "facts": facts,
            "sources": sources,
            "age_s": int(data.get("age_s", 0)),
        }
    except Exception as e:
        logger.debug(f"zerve_bridge: lookup failed ({e})")
        return None


def ingest(
    topic: str,
    facts: list[str],
    sources: Optional[list[dict]] = None,
) -> bool:
    """Push a freshly-researched fact bundle back into the cache.

    Returns True on a 2xx, False otherwise. Never raises — soft-fails
    on any error so a flaky bridge can't break a video generation.
    """
    if not is_enabled():
        return False
    if not topic or not facts:
        return False
    base = _base_url()
    timeout = float(getattr(settings, "ZERVE_BRIDGE_TIMEOUT_S", 4.0))
    channel = str(getattr(settings, "ZERVE_BRIDGE_CHANNEL_ID", "") or "")
    payload = {
        "topic": topic,
        "facts": list(facts or []),
        "sources": list(sources or []),
        "channel_id": channel or None,
    }
    try:
        r = requests.post(
            f"{base}/facts/ingest",
            json=payload, headers=_headers(), timeout=timeout,
        )
        if r.status_code // 100 != 2:
            logger.debug(
                f"zerve_bridge: ingest non-2xx ({r.status_code}) for "
                f"topic={topic!r}"
            )
            return False
        body = r.json() if r.content else {}
        logger.info(
            f"zerve_bridge: INGEST topic={topic!r} "
            f"facts_total={body.get('facts_total', '?')} "
            f"channels_total={body.get('channels_total', '?')}"
        )
        return True
    except Exception as e:
        logger.debug(f"zerve_bridge: ingest failed ({e})")
        return False
