"""
Title pattern → CTR feedback (CH).

Categorises every published video's title into a *pattern bucket* (has
number, has question, ALL-CAPS, has emoji, starts with verb, …) and
correlates those buckets with the actual card-click-rate proxy stored
in `Video.ctr` by `analytics_persist`.

The result is a weight map per pattern, persisted to
`data/title_perf.yaml`. A future `title_optimizer` module can consume
these weights to bias generation toward winning patterns; for now the
module is a pure measurement layer that feeds back into the same
banditing pattern as `hook_perf` / `music_perf`.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
PERF_PATH = _ROOT / "data" / "title_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 3
TARGET_CTR = 0.08   # 8% card-CTR = "great" baseline (Shorts norm).


PATTERNS = (
    "has_number",
    "has_question",
    "has_exclaim",
    "all_caps_word",
    "has_emoji",
    "starts_with_verb",
    "has_colon",
    "len_short",     # ≤ 35 chars
    "len_long",      # > 70 chars
)


_VERB_PREFIXES_RU = (
    "сделай", "научись", "перестань", "узнай", "посмотри", "запомни",
    "включи", "проверь", "не делай", "забудь", "попробуй",
)
_VERB_PREFIXES_EN = (
    "stop", "watch", "learn", "see", "try", "remember", "forget", "do",
    "don't", "start",
)


def classify_title(title: str) -> list[str]:
    """Return list of pattern tags that apply to `title`."""
    if not title:
        return []
    t = title.strip()
    tags: list[str] = []
    if re.search(r"\d", t):
        tags.append("has_number")
    if "?" in t:
        tags.append("has_question")
    if "!" in t:
        tags.append("has_exclaim")
    if re.search(r"\b[A-ZА-ЯЁ]{3,}\b", t):
        tags.append("all_caps_word")
    if re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", t):
        tags.append("has_emoji")
    if ":" in t:
        tags.append("has_colon")
    head = t.lower().split()[0] if t.split() else ""
    if any(head.startswith(p) for p in _VERB_PREFIXES_RU + _VERB_PREFIXES_EN):
        tags.append("starts_with_verb")
    n = len(t)
    if n <= 35:
        tags.append("len_short")
    elif n > 70:
        tags.append("len_long")
    return tags


# --------------- perf storage ---------------

def _load() -> dict:
    if not PERF_PATH.exists():
        return {"weights": {}, "detail": {}, "videos": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("weights", {})
        d.setdefault("detail", {})
        d.setdefault("videos", {})
        return d
    except Exception as e:
        logger.warning(f"title_perf: load failed ({e})")
        return {"weights": {}, "detail": {}, "videos": {}}


def record_title(video_id: int, title: str) -> None:
    """Persist video_id -> title mapping for downstream correlation."""
    if not title:
        return
    with _lock:
        d = _load()
        d["videos"][str(int(video_id))] = title
        _save(d)


def _save(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def pattern_weights() -> dict[str, float]:
    return dict(_load().get("weights") or {})


def refresh_weights() -> dict[str, float]:
    """Bucket videos by title pattern and compute mean CTR per bucket.

    Title comes from our local `videos` log (populated by `record_title`
    at publish time — Video model carries no title column). CTR comes
    from the Video.ctr column persisted by `analytics_persist`.
    """
    titles_by_id = dict(_load().get("videos") or {})
    if not titles_by_id:
        return pattern_weights()
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = (
                s.query(Video.id, Video.ctr)
                .filter(Video.ctr.isnot(None))
                .all()
            )
    except Exception as e:
        logger.warning(f"title_perf: db query failed ({e})")
        return pattern_weights()
    pairs = []
    for vid, ctr in rows:
        title = titles_by_id.get(str(int(vid)))
        if title is None:
            continue
        pairs.append((title, ctr))
    buckets: dict[str, list[float]] = {}
    for title, ctr in pairs:
        try:
            ctr_f = float(ctr or 0.0)
        except Exception:
            continue
        if ctr_f <= 0:
            continue
        for tag in classify_title(title):
            buckets.setdefault(tag, []).append(ctr_f)
    weights: dict[str, float] = {}
    detail: dict[str, dict] = {}
    for tag, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg = sum(samples) / len(samples)
        weights[tag] = round(min(1.0, avg / TARGET_CTR), 3)
        detail[tag] = {"ctr": round(avg, 4), "videos": len(samples)}
    with _lock:
        d = _load()
        d["weights"] = weights
        d["detail"] = detail
        _save(d)
    if weights:
        top = sorted(weights.items(), key=lambda x: x[1], reverse=True)[:3]
        logger.info(f"title_perf: refreshed; top patterns: {top}")
    return weights


def best_patterns(top_k: int = 3) -> list[str]:
    """Return top-K pattern tags by weight, descending."""
    weights = pattern_weights()
    if not weights:
        return []
    return [
        k for k, _ in
        sorted(weights.items(), key=lambda x: x[1], reverse=True)[:top_k]
    ]
