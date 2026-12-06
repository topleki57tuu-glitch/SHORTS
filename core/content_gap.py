"""
Content-gap finder (IH).

Surfaces "shouldn't we make a video about X?" angles by intersecting:

  - **Niche keywords** (from `settings.NICHE_KEYWORDS`) — the universe
    we COULD cover.
  - **Existing clusters** (from `core.topic_clusters.load`) — what we
    have already covered.
  - **Trend nowcasts** (from `core.trend_nowcast.load`) — what is rising
    in the wild.
  - **Viewer-asked questions** (from `comment_topics`) — what the
    audience actively wants.

A gap is a (niche_keyword, trend_topic, audience_demand) triplet whose
TF-IDF similarity to every existing cluster is below `MAX_OVERLAP`. We
score each gap by `momentum + 0.5*viewer_demand - overlap`, persist the
top-N to `data/content_gaps.yaml`, and the operator can promote any to
the Topic queue with one click via `/gap_promote N` admin command.

This is a recommendation engine, NOT autoqueue — false positives waste
budget; one operator-confirmed gap is worth ten guessed topics.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import yaml

from config import settings
from core.logger import logger
from core.text_vec import vectorise, cosine, centroid


LOG_PATH = Path("data/content_gaps.yaml")
DEFAULTS = {
    "max_overlap": 0.35,
    "top_n": 10,
}


def _niche_keywords() -> list[str]:
    raw = getattr(settings, "NICHE_KEYWORDS", None) or []
    if isinstance(raw, str):
        raw = [s.strip() for s in raw.split(",") if s.strip()]
    return [str(k) for k in raw if k]


def _existing_centroids() -> list[dict]:
    """Return cluster centroid vectors keyed by label."""
    try:
        from core import topic_clusters
        clusters = topic_clusters.load() or []
    except Exception:
        clusters = []
    out = []
    for c in clusters:
        topics = [m.get("topic") or "" for m in (c.get("members") or [])]
        if not topics:
            continue
        cent = centroid(vectorise(t) for t in topics)
        out.append({"label": c.get("label", ""), "centroid": cent, "size": c.get("size", 0)})
    return out


def _trending_topics() -> list[dict]:
    try:
        from core import trend_nowcast
        return [s for s in (trend_nowcast.load().get("scores") or [])
                if s.get("band") == "rising"]
    except Exception:
        return []


def _audience_questions() -> list[str]:
    try:
        from core import comment_topics
        # comment_topics keeps a YAML pile; peek_next consumes — so use raw load.
        path = Path("data/comment_topics.yaml")
        if path.exists():
            d = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return [str(q) for q in (d.get("queue") or d.get("questions") or [])]
    except Exception:
        pass
    return []


def _max_overlap(candidate_v: dict, centroids: list[dict]) -> tuple[float, str]:
    best, label = 0.0, ""
    for c in centroids:
        s = cosine(candidate_v, c["centroid"])
        if s > best:
            best, label = s, c["label"]
    return best, label


def find(*, top_n: int | None = None, max_overlap: float | None = None) -> list[dict]:
    """Combine signals → ranked gap list. Persists snapshot."""
    cap_n = int(top_n or DEFAULTS["top_n"])
    cap_overlap = float(max_overlap or DEFAULTS["max_overlap"])
    keywords = _niche_keywords()
    trends = _trending_topics()
    questions = _audience_questions()
    centroids = _existing_centroids()

    candidates: list[dict] = []
    # Trend ∩ niche keyword.
    for tr in trends:
        topic = tr.get("topic") or ""
        if not topic:
            continue
        v = vectorise(topic)
        if not v:
            continue
        overlap, ovr_label = _max_overlap(v, centroids)
        if overlap > cap_overlap:
            continue
        # Boost if any niche keyword appears in topic.
        kw_hit = any(kw.lower() in topic.lower() for kw in keywords)
        score = (
            float(tr.get("momentum") or 0.0)
            + (0.2 if kw_hit else 0.0)
            - overlap
        )
        candidates.append({
            "source": "trend",
            "topic": topic,
            "momentum": tr.get("momentum"),
            "overlap": round(overlap, 3),
            "overlap_with": ovr_label,
            "kw_match": kw_hit,
            "score": round(score, 4),
        })
    # Audience-asked questions that aren't covered yet.
    for q in questions[:200]:
        v = vectorise(q)
        if not v:
            continue
        overlap, ovr_label = _max_overlap(v, centroids)
        if overlap > cap_overlap:
            continue
        kw_hit = any(kw.lower() in q.lower() for kw in keywords)
        score = 0.5 + (0.2 if kw_hit else 0.0) - overlap
        candidates.append({
            "source": "viewer_question",
            "topic": q,
            "overlap": round(overlap, 3),
            "overlap_with": ovr_label,
            "kw_match": kw_hit,
            "score": round(score, 4),
        })
    candidates.sort(key=lambda c: c["score"], reverse=True)
    out = candidates[:cap_n]
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "gaps": out,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    if out:
        logger.info(f"content_gap: {len(out)} candidate gaps surfaced")
    return out


def load() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    try:
        d = yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {}
        return list(d.get("gaps") or [])
    except Exception:
        return []


__all__ = ["find", "load"]
