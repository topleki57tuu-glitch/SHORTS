"""
Lookup curated code snippets by stock-search keyword.

Used by the pipeline to swap a failed Pexels fetch for a deterministic
typewriter animation when the original scene keyword is too abstract
for stock footage (``enumerate function example``, ``list comprehension
demo``). The match is intentionally simple — substring overlap against
each snippet's ``aliases`` — so adding new patterns is a one-line YAML
change without code touchup.

Returns ``{"lang": str, "code": str, "key": str}`` on a hit, or ``None``
when the keyword has no matching snippet in the curated library.
"""
from __future__ import annotations

import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
SNIPPETS_PATH = _ROOT / "data" / "code_snippets.yaml"

_lock = threading.Lock()
_cache: dict | None = None


def _load() -> dict:
    """Read the snippets YAML once per process; cache in memory."""
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        if not SNIPPETS_PATH.exists():
            logger.warning(f"code_for_keyword: {SNIPPETS_PATH} missing — fallback disabled")
            _cache = {"snippets": {}}
            return _cache
        try:
            data = yaml.safe_load(SNIPPETS_PATH.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                data = {}
            _cache = data
        except Exception as e:
            logger.warning(f"code_for_keyword: failed to load snippets ({e})")
            _cache = {"snippets": {}}
        return _cache


def lookup(keyword: str) -> dict | None:
    """Find the best snippet whose alias overlaps the search keyword.

    Match algorithm: alias is a substring of keyword (case-insensitive)
    OR keyword is a substring of an alias. First match wins. Score
    ties broken by alias length so longer / more specific aliases beat
    short generic ones.
    """
    if not keyword or not keyword.strip():
        return None
    kw = keyword.strip().lower()
    snippets = (_load().get("snippets") or {})

    best: tuple[str, dict, int] | None = None  # (key, entry, alias_len)
    for entry_key, entry in snippets.items():
        if not isinstance(entry, dict):
            continue
        aliases = entry.get("aliases") or []
        for alias in aliases:
            if not isinstance(alias, str):
                continue
            a = alias.lower().strip()
            if not a:
                continue
            if a in kw or kw in a:
                score = len(a)
                if best is None or score > best[2]:
                    best = (entry_key, entry, score)
                break  # any alias hit per entry is enough; move on
    if best is None:
        return None
    key, entry, _ = best
    code = entry.get("code") or ""
    lang = entry.get("lang") or "python"
    if not code.strip():
        return None
    return {"lang": lang, "code": code, "key": key}


def reset_cache() -> None:
    """Test hook — drop the in-process YAML cache so monkeypatches stick."""
    global _cache
    with _lock:
        _cache = None


__all__ = ["lookup", "reset_cache", "SNIPPETS_PATH"]
