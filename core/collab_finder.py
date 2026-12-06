"""
Collab / feature finder (GA).

Surfaces YouTube channels in your niche that share audience signals with
yours, ranked by collab-fit score. The channel-fit metric is computed
purely from public Data API signals — no scraping:

  - **Niche overlap**: % of channel's recent uploads matching your
    `NICHE_KEYWORDS` (regex on titles + descriptions).
  - **Size band**: prefer channels within ±10x your subscriber count
    (collabs work best when neither side is dwarfed).
  - **Upload cadence**: at least 2 Shorts/week (active partner).
  - **Engagement**: like/view ≥ 3% on top 5 recent uploads.

Output is a ranked list of `{channel_id, handle, fit_score, reasons[]}`
written to `data/collab_candidates.yaml`. The Telegram admin command
`/collabs` shows the top 5; the operator can manually reach out.

We DO NOT auto-DM creators — outbound automation in someone else's inbox
is a fast track to ban-hammer and burnt reputation. This module is a
research tool, not a spam cannon.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import yaml

from config import settings
from core.logger import logger


LOG_PATH = Path("data/collab_candidates.yaml")
DEFAULT_KEYWORDS = ["AI", "GPT", "ChatGPT", "automat", "prompt", "Python"]
SIZE_BAND_MIN = 0.1   # 1/10x our subs
SIZE_BAND_MAX = 10.0


def _niche_regex() -> re.Pattern:
    raw = getattr(settings, "NICHE_KEYWORDS", None) or DEFAULT_KEYWORDS
    if isinstance(raw, str):
        raw = [s.strip() for s in raw.split(",") if s.strip()]
    return re.compile(
        "|".join(re.escape(k) for k in raw),
        re.IGNORECASE | re.UNICODE,
    )


def _engagement_pct(stats: dict) -> float:
    try:
        views = float(stats.get("viewCount") or 0)
        likes = float(stats.get("likeCount") or 0)
        if views < 1:
            return 0.0
        return likes / views * 100.0
    except (TypeError, ValueError):
        return 0.0


def score_channel(meta: dict, *, our_subs: int) -> dict:
    """Compute fit score 0..1 + reasons list for a candidate channel."""
    sub_count = int(meta.get("subscriberCount") or 0)
    reasons: list[str] = []
    score = 0.0
    # Niche overlap.
    overlap_pct = float(meta.get("niche_overlap_pct") or 0.0)
    if overlap_pct >= 60:
        score += 0.40; reasons.append(f"niche overlap {overlap_pct:.0f}%")
    elif overlap_pct >= 30:
        score += 0.20; reasons.append(f"niche overlap {overlap_pct:.0f}%")
    # Size band.
    if our_subs > 0 and sub_count > 0:
        ratio = sub_count / our_subs
        if SIZE_BAND_MIN <= ratio <= SIZE_BAND_MAX:
            score += 0.25; reasons.append(f"size match (×{ratio:.1f})")
    # Engagement.
    eng = float(meta.get("engagement_pct") or 0.0)
    if eng >= 5.0:
        score += 0.20; reasons.append(f"engagement {eng:.1f}%")
    elif eng >= 3.0:
        score += 0.10; reasons.append(f"engagement {eng:.1f}%")
    # Cadence.
    cadence = int(meta.get("uploads_last_30d") or 0)
    if cadence >= 8:
        score += 0.15; reasons.append(f"{cadence} uploads/30d")
    elif cadence >= 2:
        score += 0.07; reasons.append(f"{cadence} uploads/30d")
    return {
        "channel_id": meta.get("channel_id"),
        "handle": meta.get("handle") or meta.get("title"),
        "subs": sub_count,
        "fit_score": round(min(1.0, score), 3),
        "reasons": reasons,
    }


def rank_candidates(
    candidates: Iterable[dict], *, our_subs: int, top_n: int = 10,
) -> list[dict]:
    scored = [score_channel(c, our_subs=our_subs) for c in candidates]
    scored.sort(key=lambda c: c["fit_score"], reverse=True)
    return scored[:top_n]


def annotate_with_niche(candidates: Iterable[dict]) -> list[dict]:
    """Compute `niche_overlap_pct` for each candidate from their recent
    upload titles list (`recent_titles` key)."""
    rx = _niche_regex()
    out = []
    for c in candidates:
        c = dict(c)
        titles = c.get("recent_titles") or []
        if titles:
            hits = sum(1 for t in titles if rx.search(t or ""))
            c["niche_overlap_pct"] = (hits / len(titles)) * 100.0
        else:
            c.setdefault("niche_overlap_pct", 0.0)
        out.append(c)
    return out


def persist(candidates: list[dict]) -> Path:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "candidates": candidates,
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    logger.info(f"collab_finder: {len(candidates)} candidates persisted")
    return LOG_PATH


__all__ = ["score_channel", "rank_candidates", "annotate_with_niche", "persist"]
