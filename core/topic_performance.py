"""
Topic performance analyzer + auto-pruning.

Goal: stop wasting compute + API quota on topics that chronically underperform.
Logic:
  1. Look at every published video with Analytics data.
  2. Extract content keywords from each video's topic (Russian + fallback).
  3. Aggregate retention/views per keyword.
  4. Maintain a banlist of keywords whose avg retention < threshold
     across >= MIN_SAMPLES videos. Also maintain a "favored" list for high-retention.
  5. `is_topic_banned(topic)` filters new topics against the banlist.

Banlist persistence: `data/topic_banlist.yaml` (safe to edit/delete by hand).
"""

import re
import threading
from collections import defaultdict
from pathlib import Path

import yaml

from core.db import db
from core.logger import logger
from core.models import Video


# --- Config ---
MIN_SAMPLES = 2           # need at least N videos for a keyword to be judgeable
BAN_THRESHOLD_PCT = 30.0  # keyword banned if avg retention < 30% (across MIN_SAMPLES)
FAVOR_THRESHOLD_PCT = 65.0  # high performers that get boosted in trend picks
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
BANLIST_PATH = DATA_DIR / "topic_banlist.yaml"
_lock = threading.Lock()

# Very common Russian stopwords we must ignore when extracting keywords.
_STOP = {
    "как", "что", "где", "когда", "почему", "зачем", "какой", "какая", "какие",
    "и", "или", "но", "а", "же", "ли", "да", "нет", "не", "ни", "ещё", "уже",
    "в", "на", "по", "за", "от", "до", "из", "к", "с", "у", "о", "об", "для",
    "про", "при", "над", "под", "без", "между", "через",
    "это", "этот", "эта", "эти", "тот", "та", "те",
    "я", "ты", "он", "она", "оно", "мы", "вы", "они", "меня", "тебя", "его", "её",
    "мой", "твой", "наш", "ваш", "их", "свой",
    "быть", "есть", "был", "была", "было", "были", "будет", "стать", "стал",
    "который", "которая", "которое",
    "все", "всё", "всех", "всем", "ваш", "наш",
    "shorts", "short", "видео", "факты", "факт",
}

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9\-]{3,}")


def _tokens(text: str) -> list[str]:
    toks = []
    for w in _WORD_RE.findall(text.lower()):
        w = w.strip("-")
        if len(w) < 4 or w in _STOP:
            continue
        toks.append(w)
    return toks


def _load_banlist() -> dict:
    if not BANLIST_PATH.exists():
        return {"banned": [], "favored": [], "updated_at": None, "auto": True}
    try:
        with open(BANLIST_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        data.setdefault("banned", [])
        data.setdefault("favored", [])
        data.setdefault("auto", True)
        return data
    except Exception as e:
        logger.warning(f"banlist load failed ({e}); using empty")
        return {"banned": [], "favored": [], "auto": True}


def _save_banlist(data: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(BANLIST_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def compute_keyword_performance() -> list[dict]:
    """Aggregate retention/views per keyword across published videos.

    Returns list[{keyword, videos, avg_retention, avg_views}] sorted by retention.
    """
    with db.get_session() as session:
        # Materialize primitives inside the session so we can use them after close.
        vids = [
            (v.external_id, v.topic or "")
            for v in session.query(Video).all()
            if v.external_id
        ]

    if not vids:
        return []

    eids = [eid for eid, _ in vids]
    try:
        from core.youtube_stats import fetch_stats
        stats = fetch_stats(eids)
    except Exception as e:
        logger.debug(f"topic_performance: youtube_stats unavailable ({e})")
        stats = {}
    try:
        from core.youtube_analytics import fetch_retention
        analytics = fetch_retention(eids, days=90)
    except Exception as e:
        logger.debug(f"topic_performance: youtube_analytics unavailable ({e})")
        analytics = {}

    # keyword -> list of (retention_pct, views)
    per_kw: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for eid, topic in vids:
        ret = float(analytics.get(eid, {}).get("avg_view_percentage", 0.0) or 0.0)
        views = int(stats.get(eid, {}).get("viewCount", 0) or 0)
        # Skip videos we don't have retention for yet.
        if ret <= 0:
            continue
        for kw in set(_tokens(topic)):
            per_kw[kw].append((ret, views))

    rows = []
    for kw, samples in per_kw.items():
        if len(samples) < 1:
            continue
        avg_ret = sum(s[0] for s in samples) / len(samples)
        avg_views = sum(s[1] for s in samples) / len(samples)
        rows.append({
            "keyword": kw,
            "videos": len(samples),
            "avg_retention": round(avg_ret, 1),
            "avg_views": round(avg_views, 1),
        })
    rows.sort(key=lambda r: (r["avg_retention"], r["videos"]))
    return rows


def refresh_banlist() -> dict:
    """Recompute and persist banlist/favored lists. Returns the new banlist dict.

    Also writes a `weights` dict mapping keyword -> float growth-score so the
    trends picker can RANK favored keywords (not just include/exclude). The
    growth-score combines retention (% of audience watched) and views (audience
    size) via log-normalisation, which gives more lift to keywords that both
    retain AND reach.
    """
    import math
    with _lock:
        data = _load_banlist()
        if not data.get("auto", True):
            logger.info("topic banlist: auto-refresh disabled; keeping manual lists")
            return data
        rows = compute_keyword_performance()
        banned, favored = [], []
        weights: dict[str, float] = {}
        for r in rows:
            if r["videos"] < MIN_SAMPLES:
                continue
            # growth_score = retention% × log10(1 + avg_views). A keyword with
            # 60% retention and 1000 avg views beats one with 70%/50 avg views.
            growth = float(r["avg_retention"]) * math.log10(1 + float(r["avg_views"]))
            weights[r["keyword"]] = round(growth, 3)
            if r["avg_retention"] < BAN_THRESHOLD_PCT:
                banned.append(r["keyword"])
            elif r["avg_retention"] >= FAVOR_THRESHOLD_PCT:
                favored.append(r["keyword"])

        # Top growth keywords get boosted to favored even if retention bucket
        # didn't qualify them — high views often matter more for Shorts reach.
        if weights:
            top_growth = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
            for kw, sc in top_growth[:10]:
                if kw not in favored and sc > 0:
                    favored.append(kw)

        # Preserve user-added manual entries prefixed with "!" (optional convention).
        manual = [k for k in data.get("banned", []) if k.startswith("!")]
        data["banned"] = sorted(set(manual + banned))
        data["favored"] = sorted(set(favored))
        data["weights"] = weights
        import datetime as _dt
        data["updated_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
        _save_banlist(data)
        logger.info(
            f"topic banlist updated: banned={len(data['banned'])} "
            f"favored={len(data['favored'])} weighted={len(weights)}"
        )
        return data


def keyword_weights() -> dict[str, float]:
    """Return per-keyword growth scores (higher = better) for ranking topics."""
    return dict(_load_banlist().get("weights") or {})


def is_topic_banned(topic: str) -> tuple[bool, list[str]]:
    """Return (banned?, matched_keywords)."""
    data = _load_banlist()
    banned = {k.lstrip("!") for k in data.get("banned", [])}
    if not banned:
        return False, []
    toks = set(_tokens(topic))
    hits = sorted(toks & banned)
    return (len(hits) > 0), hits


def _seed_favored_keywords() -> list[str]:
    """Cold-start booster: read pre-curated keywords from a niche
    seed file (e.g. ``data/topics_seed_ru_ai.yaml``).

    Until real retention data exists for ≥MIN_SAMPLES videos, the
    auto-banlist refresh produces an empty ``favored`` list and the
    trends_source picker has nothing to weight. Pre-loading a
    hand-curated list of keywords known to work in the chosen niche
    gives the picker a reasonable bias from video #1.

    Once retention data accumulates, ``refresh_banlist`` overwrites
    the YAML's ``favored`` list with auto-derived keywords; the seed
    list keeps acting as a floor so high-RPM niche keywords never
    fully drop out of the picker even if a bad week tanks retention.
    """
    seed_path = DATA_DIR / "topics_seed_ru_ai.yaml"
    if not seed_path.exists():
        return []
    try:
        with open(seed_path, encoding="utf-8") as f:
            seed = yaml.safe_load(f) or {}
        return [str(k).lower() for k in (seed.get("seed_favored_keywords") or [])
                if k]
    except Exception as e:
        logger.debug(f"seed favored load failed ({e})")
        return []


def favored_keywords() -> list[str]:
    """Auto-derived favored ∪ niche seed list. The union ensures the
    picker always has a non-empty bias even on day 1."""
    auto = list(_load_banlist().get("favored", []))
    seed = _seed_favored_keywords()
    if not seed:
        return auto
    # Preserve auto-list ordering then append unique seed keywords.
    seen = set(auto)
    out = list(auto)
    for kw in seed:
        if kw not in seen:
            out.append(kw)
            seen.add(kw)
    return out


def get_snapshot() -> dict:
    """For the dashboard: ranked performance + current lists."""
    rows = compute_keyword_performance()
    data = _load_banlist()
    return {
        "performance": rows,
        "banned": data.get("banned", []),
        "favored": data.get("favored", []),
        "thresholds": {
            "ban_below_pct": BAN_THRESHOLD_PCT,
            "favor_above_pct": FAVOR_THRESHOLD_PCT,
            "min_samples": MIN_SAMPLES,
        },
        "updated_at": data.get("updated_at"),
    }
