"""
Viral hook template enforcer (CB).

Loads a bank of proven Shorts hook templates (POV, Wait for it, Nobody
talks about, Stop scrolling, …) and exposes a bandit-driven picker. The
chosen template's prompt_instruction is appended to the LLM generator's
system prompt. A regex post-check confirms the rendered first sentence
actually matches the template.

Bandit credits retention per template via the same shape as `hook_perf`.
"""
from __future__ import annotations

import random
import re
import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_PATH = _ROOT / "data" / "viral_templates.yaml"
PERF_PATH = _ROOT / "data" / "viral_templates_perf.yaml"
_lock = threading.Lock()
MIN_SAMPLES = 2
SUB_RATE_TARGET_RET_PCT = 75.0


def _load_templates() -> list[dict]:
    if not TEMPLATES_PATH.exists():
        return []
    try:
        with open(TEMPLATES_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return list(data.get("templates") or [])
    except Exception as e:
        logger.warning(f"viral_templates: load failed ({e})")
        return []


def list_templates() -> list[dict]:
    return _load_templates()


def template_ids() -> list[str]:
    return [t["id"] for t in _load_templates() if t.get("id")]


def get_template(tid: str) -> dict | None:
    for t in _load_templates():
        if t.get("id") == tid:
            return t
    return None


# --------------- perf storage ---------------

def _load_perf() -> dict:
    if not PERF_PATH.exists():
        return {"videos": {}, "weights": {}}
    try:
        with open(PERF_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("videos", {})
        d.setdefault("weights", {})
        return d
    except Exception as e:
        logger.warning(f"viral_templates: perf load failed ({e})")
        return {"videos": {}, "weights": {}}


def _save_perf(d: dict) -> None:
    PERF_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PERF_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def template_weights() -> dict[str, float]:
    return dict(_load_perf().get("weights") or {})


def record_choice(video_id: int, template_id: str) -> None:
    if not template_id:
        return
    with _lock:
        d = _load_perf()
        d["videos"][str(int(video_id))] = template_id
        _save_perf(d)


def refresh_weights() -> dict[str, float]:
    d = _load_perf()
    by_video = d.get("videos") or {}
    if not by_video:
        return {}
    try:
        from core.db import db
        from core.models import Video
        with db.get_session() as s:
            rows = s.query(Video.id, Video.views, Video.avg_view_pct).all()
    except Exception as e:
        logger.warning(f"viral_templates: db query failed ({e})")
        return template_weights()
    stats = {int(vid): (int(v or 0), float(r or 0.0)) for vid, v, r in rows}
    buckets: dict[str, list[float]] = {}
    for vid_str, tid in by_video.items():
        try:
            v = int(vid_str)
        except (TypeError, ValueError):
            continue
        views, ret = stats.get(v, (0, 0.0))
        if views < 50 or ret <= 0:
            continue
        buckets.setdefault(tid, []).append(ret)
    weights: dict[str, float] = {}
    for tid, samples in buckets.items():
        if len(samples) < MIN_SAMPLES:
            continue
        avg = sum(samples) / len(samples)
        weights[tid] = round(min(1.0, avg / SUB_RATE_TARGET_RET_PCT), 3)
    with _lock:
        d = _load_perf()
        d["weights"] = weights
        _save_perf(d)
    logger.info(f"viral_templates: weights refreshed: {weights}")
    return weights


# --------------- picker ---------------

def pick_template(*, epsilon: float = 0.30, lang: str | None = None) -> dict | None:
    """Bandit-pick a template. epsilon-greedy over retention weights."""
    pool = _load_templates()
    if lang:
        pool = [
            t for t in pool
            if (t.get("target_lang") or "any") in ("any", lang)
        ]
    if not pool:
        return None
    if random.random() < max(0.0, min(1.0, epsilon)):
        return random.choice(pool)
    weights_map = template_weights()
    weights = []
    for t in pool:
        w = weights_map.get(t.get("id"))
        weights.append(0.6 if w is None else 0.2 + float(w))
    try:
        return random.choices(pool, weights=weights, k=1)[0]
    except Exception:
        return random.choice(pool)


# --------------- validation ---------------

def matches_template(script: str, template: dict) -> bool:
    """Return True if the first sentence of `script` matches template regex."""
    if not script or not template:
        return False
    pat = template.get("validation_pattern") or ""
    if not pat:
        return True
    first = re.split(r"(?<=[.!?])\s+", script.strip())[0]
    try:
        return bool(re.search(pat, first, re.IGNORECASE | re.UNICODE))
    except re.error:
        return False


def prompt_fragment(template: dict) -> str:
    inst = (template or {}).get("prompt_instruction") or ""
    if not inst:
        return ""
    return (
        "\n\n[VIRAL TEMPLATE — обязательно]\n"
        f"Применённый шаблон hook'а: '{template.get('name')}'\n"
        f"{inst.strip()}"
    )
