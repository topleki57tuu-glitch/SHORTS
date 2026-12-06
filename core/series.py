"""
Series / content plan manager.

A series is 5–10 connected episodes on one theme. Each episode ends with a
teaser hook for the next → drives retention, subscribes, multi-video watch-time.

Data layout (single YAML, `data/series.yaml`):
  active_series: "ai-basics"
  series:
    ai-basics:
      theme: "Что нейросети умеют на самом деле"
      created_at: ...
      episodes:
        - n: 1
          topic: "Почему нейросети не понимают слова"
          status: queued|generating|published|failed
          video_id: null
        - ...

Pipeline usage:
  * `next_pending_config()` — returns topic config dict for the scheduler.
    Injects the teaser hint for the next-episode beat in the prompt.
  * `mark_progress(topic, video_id, status)` — call from pipeline after a series
    episode finishes.

LLM planner:
  * `plan_series(theme, n=7)` asks the LLM for N connected, escalating episode
    topics tied to one theme. Saves as new series and activates it.
"""

import datetime as _dt
import json
import re
import threading
from pathlib import Path

import yaml

from core.llm_service import llm_service
from core.logger import logger


DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SERIES_PATH = DATA_DIR / "series.yaml"
_lock = threading.Lock()


# ---------- Storage ----------

def _load() -> dict:
    if not SERIES_PATH.exists():
        return {"active_series": None, "series": {}}
    try:
        with open(SERIES_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {"active_series": None, "series": {}}
    except Exception as e:
        logger.warning(f"series load failed ({e})")
        return {"active_series": None, "series": {}}


def _save(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(SERIES_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


# ---------- Planner ----------

_PLANNER_SYSTEM_RU = (
    "Ты — редактор YouTube Shorts серии на русском. "
    "Тебе дают тему (одну нишу). Ты возвращаешь ПЛАН из N эпизодов. "
    "Каждый эпизод — ЕДИНИЧНАЯ русская тема (30–45 секунд), связанная с общей нишей. "
    "Эпизоды идут по нарастанию глубины: 1) цепляющий общий обзор, "
    "2–3) базовые инсайты, 4–6) неочевидные детали, 7+) практическая выгода. "
    "Возвращай ТОЛЬКО JSON: "
    '{"episodes":[{"n":1,"topic":"..."},...]}'
)


async def plan_series(theme: str, n: int = 7) -> str | None:
    """LLM-generate and save a new series. Returns series_id."""
    n = max(3, min(12, int(n)))
    prompt = (
        f"Тема ниши: {theme}\n"
        f"Сделай план из РОВНО {n} эпизодов. JSON:"
    )
    try:
        raw = await llm_service.generate(prompt, _PLANNER_SYSTEM_RU)
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        data = json.loads(m.group(0) if m else raw)
        eps = data.get("episodes") or []
        episodes = []
        for i, e in enumerate(eps[:n], 1):
            topic = str(e.get("topic", "")).strip()
            if not topic:
                continue
            episodes.append({
                "n": i, "topic": topic, "status": "queued", "video_id": None,
            })
        if not episodes:
            logger.warning("plan_series: LLM returned empty list")
            return None
    except Exception as e:
        logger.warning(f"plan_series failed ({e})")
        return None

    sid = _slug(theme)
    with _lock:
        d = _load()
        d.setdefault("series", {})
        d["series"][sid] = {
            "theme": theme,
            "created_at": _now(),
            "episodes": episodes,
        }
        d["active_series"] = sid
        _save(d)
    logger.info(f"series planned: '{theme}' ({len(episodes)} eps) id={sid}")
    return sid


def _slug(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s[:40] or f"series-{int(_dt.datetime.now(_dt.timezone.utc).timestamp())}"


# ---------- Runtime ----------

def snapshot() -> dict:
    """For dashboard display."""
    return _load()


def set_active(series_id: str | None) -> dict:
    with _lock:
        d = _load()
        if series_id is None or series_id in d.get("series", {}):
            d["active_series"] = series_id
            _save(d)
        return d


def next_pending_config() -> dict | None:
    """Return the next queued episode as a pipeline task config, or None."""
    d = _load()
    sid = d.get("active_series")
    if not sid or sid not in d.get("series", {}):
        return None
    s = d["series"][sid]
    eps = s.get("episodes", [])

    # Find next queued / failed episode.
    nxt = None
    for ep in eps:
        if ep["status"] in ("queued", "failed"):
            nxt = ep
            break
    if not nxt:
        logger.info(f"series '{sid}' complete — no pending episodes")
        return None

    # Optional: peek next episode topic for the closing "loop" teaser.
    peek_next = None
    found_current = False
    for ep in eps:
        if found_current and ep["status"] == "queued":
            peek_next = ep["topic"]
            break
        if ep is nxt:
            found_current = True

    teaser_hint = ""
    if peek_next:
        teaser_hint = (
            f" В финале намекни на следующий эпизод серии: «{peek_next}» "
            f"— без прямого анонса, одним интригующим вопросом."
        )

    return {
        "topic": nxt["topic"],
        "format_type": "educational",
        "hook_style": "curiosity",
        "content_type": "fact",
        "cta_type": "follow",
        "series_id": sid,
        "series_episode": nxt["n"],
        "series_teaser_hint": teaser_hint.strip(),
    }


def mark_progress(series_id: str, episode_n: int, *, video_id: int = None,
                  status: str = None) -> None:
    """Update a single episode's state."""
    with _lock:
        d = _load()
        s = d.get("series", {}).get(series_id)
        if not s:
            return
        for ep in s.get("episodes", []):
            if ep.get("n") == episode_n:
                if status:
                    ep["status"] = status
                if video_id is not None:
                    ep["video_id"] = video_id
                break
        _save(d)
