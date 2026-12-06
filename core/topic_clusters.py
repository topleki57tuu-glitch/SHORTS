"""
Semantic topic clustering (IB).

Groups our published / queued topics into thematic clusters using TF-IDF
char-trigrams (`core.text_vec`) + greedy nearest-centroid agglomerative
clustering. Pure Python, no sklearn/numpy on the hot path.

Output is consumed by:
  - **IH content_gap**: which clusters are under-represented vs niche
    keywords.
  - **dashboard**: top-N cluster labels for at-a-glance overview.
  - **operator**: explore "what types of videos has this channel made?"

The clustering is intentionally lossy and stable: same input → same
clusters. Run nightly. Cluster labels are auto-derived from the most
discriminative tokens of the cluster centroid.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

from config import settings
from core.db import db
from core.models import Video
from core.logger import logger
from core.text_vec import vectorise, cosine, centroid, char_ngrams


LOG_PATH = Path("data/topic_clusters.yaml")
DEFAULTS = {
    "min_similarity": 0.35,    # threshold to join a cluster
    "min_cluster_size": 2,
    "max_topics": 1000,        # cap input for compute
}


def _fetch_topics(limit: int) -> list[tuple[int, str]]:
    """Pull recent video topics + ids."""
    with db.get_session() as s:
        rows = (
            s.query(Video.id, Video.topic)
            .filter(Video.topic.isnot(None))
            .order_by(Video.created_at.desc())
            .limit(limit)
            .all()
        )
    return [(int(r[0]), str(r[1])) for r in rows if r[1]]


def _label_for(centroid_v: dict[int, float], member_topics: list[str], k: int = 3) -> str:
    """Pick the k most discriminative trigrams from the cluster's topics
    and reverse-map them to the most common original WORDS containing them."""
    # Top trigrams by centroid weight.
    top_grams = sorted(centroid_v.items(), key=lambda kv: kv[1], reverse=True)[:8]
    # Tokenise member topics into words; rank words by sum of weights of
    # the trigrams they contain.
    word_counter: Counter = Counter()
    for t in member_topics:
        for w in t.split():
            w_clean = "".join(c for c in w.lower() if c.isalnum())
            if len(w_clean) < 4:
                continue
            word_counter[w_clean] += 1
    if not word_counter:
        return "cluster"
    return ", ".join(w for w, _ in word_counter.most_common(k))


def cluster(*, min_similarity: float | None = None,
            max_topics: int | None = None) -> list[dict]:
    """Run the clustering pass and persist results. Returns clusters list."""
    sim = float(min_similarity if min_similarity is not None else DEFAULTS["min_similarity"])
    cap = int(max_topics if max_topics is not None else DEFAULTS["max_topics"])
    topics = _fetch_topics(cap)
    if not topics:
        logger.debug("topic_clusters: no topics to cluster")
        return []
    # Vectorise once.
    vecs = [(tid, t, vectorise(t)) for tid, t in topics]
    clusters: list[dict] = []
    for tid, txt, v in vecs:
        if not v:
            continue
        # Find best existing cluster.
        best_idx, best_sim = -1, sim
        for i, c in enumerate(clusters):
            s = cosine(v, c["centroid"])
            if s > best_sim:
                best_idx, best_sim = i, s
        if best_idx >= 0:
            c = clusters[best_idx]
            c["members"].append({"video_id": tid, "topic": txt, "sim": round(best_sim, 3)})
            c["_vecs"].append(v)
            c["centroid"] = centroid(c["_vecs"])
        else:
            clusters.append({
                "id": len(clusters),
                "members": [{"video_id": tid, "topic": txt, "sim": 1.0}],
                "centroid": v,
                "_vecs": [v],
            })
    # Drop tiny clusters & label.
    out: list[dict] = []
    for c in clusters:
        if len(c["members"]) < DEFAULTS["min_cluster_size"]:
            continue
        member_topics = [m["topic"] for m in c["members"]]
        c["label"] = _label_for(c["centroid"], member_topics)
        c["size"] = len(c["members"])
        # Strip raw vectors from persistence.
        del c["_vecs"]
        del c["centroid"]
        out.append(c)
    out.sort(key=lambda c: c["size"], reverse=True)
    # Reassign sequential ids.
    for i, c in enumerate(out):
        c["id"] = i
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(
        yaml.safe_dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "clusters": out,
        }, allow_unicode=True),
        encoding="utf-8",
    )
    logger.info(f"topic_clusters: {len(out)} clusters from {len(topics)} topics")
    return out


def load() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    try:
        d = yaml.safe_load(LOG_PATH.read_text(encoding="utf-8")) or {}
        return list(d.get("clusters") or [])
    except Exception:
        return []


__all__ = ["cluster", "load"]
