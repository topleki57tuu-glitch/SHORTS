"""
Brand-safe content filter (FG).

YouTube's monetization policy demonetizes (or limits ad-serving on) videos
that contain certain trigger words/phrases — graphic violence, certain
political/medical claims, "shocking" framing, profanity, dangerous-acts
language, etc. This module runs a fast, deterministic keyword/regex gate
over the final script BEFORE TTS rendering, returning:

    {
        "safe": bool,
        "score": float,          # 0..1 risk score
        "hits": list[dict],      # which patterns matched
        "advertiser_friendly": bool,  # stricter threshold
    }

Two thresholds:
  - `unsafe` (score > 0.7): block publication entirely. The pipeline will
    quarantine the video and alert the owner via Telegram.
  - `limited` (score > 0.3): publish but disable monetization features
    (no sponsor slot, no membership push). Logged for review.

The keyword lists are intentionally compact and easy to tune from YAML.
This is NOT a substitute for YouTube's actual classifier — it's a
pre-flight check to avoid the obvious LPM (Limited or No Ads) traps.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

import yaml

from config import settings
from core.logger import logger


DEFAULT_KEYWORDS = {
    # category -> list of regex fragments (case-insensitive)
    "violence": [
        r"\bkill(ed|ing|s)?\b", r"\bmurder", r"\bgun(s|shot)?\b",
        r"\bweapon", r"\bdeath", r"\bblood", r"\bтерак", r"\bубийств",
        r"\bоруж", r"\bсмерт",
    ],
    "profanity": [
        r"\bf[u*\-_ ]ck", r"\bsh[i*\-_ ]t\b", r"\bbitch\b", r"\basshole\b",
        r"\bхуй", r"\bпизд", r"\bебать", r"\bблядь", r"\bговн[оa]\b",
    ],
    "medical_claims": [
        r"\bcure(s|d)?\s+(cancer|covid|aids|diabetes)",
        r"\bвылеч(и|ит)\s+(рак|ковид|спид|диабет)",
        r"\bgovernment\s+hides", r"\bbig\s+pharma\s+hides",
    ],
    "shock_clickbait": [
        r"\byou won't believe", r"\bshocking\s+truth",
        r"\bвы не поверите", r"\bшокирующ",
    ],
    "dangerous_acts": [
        r"\bDIY\s+(bomb|explosive|weapon)", r"\bself[\- ]harm",
        r"\bsuicide\b", r"\bself[\- ]immolat",
        r"\bсамоубий", r"\bсуицид",
    ],
    "hate_speech": [
        r"\b(racial|ethnic)\s+slur", r"\bnazis?\s+were\s+right",
    ],
}

# Per-category weight contribution to the final risk score (0..1).
WEIGHTS = {
    "violence": 0.20,
    "profanity": 0.35,
    "medical_claims": 0.45,
    "shock_clickbait": 0.10,
    "dangerous_acts": 0.80,
    "hate_speech": 0.85,
}

UNSAFE_THRESHOLD = 0.70
LIMITED_THRESHOLD = 0.30

_CACHE: dict[str, list[re.Pattern]] | None = None


def _load_keywords() -> dict[str, list[re.Pattern]]:
    """Load keywords from YAML override if present, else built-in defaults."""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    raw = DEFAULT_KEYWORDS
    path = Path("data/brand_safe.yaml")
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict) and data:
                raw = {k: list(v) for k, v in data.items() if isinstance(v, list)}
        except Exception as e:
            logger.warning(f"brand_safe: YAML override failed ({e}); using defaults")
    compiled: dict[str, list[re.Pattern]] = {}
    for cat, patterns in raw.items():
        compiled[cat] = []
        for p in patterns:
            try:
                compiled[cat].append(re.compile(p, re.IGNORECASE | re.UNICODE))
            except re.error:
                continue
    _CACHE = compiled
    return compiled


def _scan(text: str, patterns: dict[str, list[re.Pattern]]) -> list[dict]:
    out: list[dict] = []
    for cat, regs in patterns.items():
        for r in regs:
            m = r.search(text)
            if m:
                out.append({
                    "category": cat,
                    "pattern": r.pattern,
                    "match": m.group(0)[:40],
                })
    return out


def evaluate(text: str) -> dict:
    """Run the brand-safe scan over arbitrary text (script, title, etc.)."""
    if not text:
        return {"safe": True, "score": 0.0, "hits": [], "advertiser_friendly": True}
    patterns = _load_keywords()
    hits = _scan(text, patterns)
    # Score = sum of category weights for unique categories matched, capped 1.0.
    matched_cats = {h["category"] for h in hits}
    score = min(1.0, sum(WEIGHTS.get(c, 0.1) for c in matched_cats))
    safe = score < UNSAFE_THRESHOLD
    advertiser_friendly = score < LIMITED_THRESHOLD
    return {
        "safe": safe,
        "score": round(score, 3),
        "hits": hits,
        "advertiser_friendly": advertiser_friendly,
        "matched_categories": sorted(matched_cats),
    }


def check_or_block(text: str, *, label: str = "script") -> tuple[bool, dict]:
    """Convenience for pipeline gates.

    Returns (ok_to_publish, report). If `ok_to_publish` is False, caller
    must abort the pipeline and quarantine the artifact.
    """
    if not getattr(settings, "BRAND_SAFE_ENABLED", True):
        return True, {"safe": True, "score": 0.0, "hits": [], "advertiser_friendly": True}
    report = evaluate(text)
    if not report["safe"]:
        logger.warning(
            f"brand_safe: {label} BLOCKED score={report['score']} "
            f"categories={report['matched_categories']}"
        )
    elif not report["advertiser_friendly"]:
        logger.info(
            f"brand_safe: {label} limited-ads risk score={report['score']} "
            f"categories={report['matched_categories']}"
        )
    return report["safe"], report


__all__ = ["evaluate", "check_or_block", "UNSAFE_THRESHOLD", "LIMITED_THRESHOLD"]
