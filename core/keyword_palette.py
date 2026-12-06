"""
Semantic colour palette for karaoke-subtitle words.

Replaces the binary `is_emphasis → orange-red else yellow` rule with a
small classifier that tags each ACTIVE word as one of:

  - "warning"   error / loss / risk vocabulary       → red
  - "win"       solution / speed / breakthrough       → green
  - "proper"    proper noun / brand / product         → cyan
  - "number"    digit-bearing token (87%, 2017)       → orange-red (legacy emphasis)
  - "emphasis"  curated power stems / ALL-CAPS token  → orange-red
  - "plain"     anything else                         → yellow (legacy active colour)

Word lists live in `data/keyword_palette.yaml` (auto-created on first
load) so non-engineers can extend without touching code. Falls back to
the in-module defaults when the YAML is missing.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "data" / "keyword_palette.yaml"
_lock = threading.Lock()


# --------------- defaults ---------------

DEFAULT_WARNING = [
    "опасно", "опасность", "ошибка", "ошибки", "ошибку", "провал", "провалил",
    "ловушка", "ломает", "сломал", "теряет", "теряете", "потерял", "потеря",
    "плохо", "ужас", "вред", "вредно", "неправильно", "врёт", "обман",
    "danger", "error", "fail", "failure", "lose", "lost", "wrong", "trap",
]
DEFAULT_WIN = [
    "решение", "лайфхак", "лайфхаки", "секрет", "трюк", "хак", "работает",
    "быстрее", "проще", "правильно", "победил", "победа", "успех", "лучший",
    "идеально", "оптимально", "выигрыш", "впервые",
    "solution", "trick", "hack", "faster", "best", "win", "won", "fixed",
]
DEFAULT_PROPER_BRAND_HINTS = [
    "google", "openai", "github", "microsoft", "apple", "amazon", "meta",
    "tesla", "tiktok", "youtube", "instagram", "telegram", "spacex",
    "anthropic", "claude", "chatgpt", "gpt", "copilot", "cursor",
    "python", "javascript", "rust", "linux", "windows",
]

# Output color mapping. RGBA tuples plus optional capsule fill.
COLORS = {
    "warning":  ((255, 70, 70, 255),  (255, 70, 70, 100)),     # red
    "win":      ((40, 220, 110, 255), (40, 220, 110, 95)),     # green
    "proper":   ((90, 200, 250, 255), (90, 200, 250, 90)),     # cyan
    "number":   ((255, 80, 50, 255),  (255, 80, 50, 110)),     # orange-red
    "emphasis": ((255, 80, 50, 255),  (255, 80, 50, 110)),     # orange-red
    "plain":    ((255, 232, 0, 255),  (34, 211, 238, 90)),     # yellow + cyan glow
}


# --------------- loader ---------------

def _ensure_default_exists() -> None:
    if CONFIG_PATH.exists():
        return
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "warning": list(DEFAULT_WARNING),
        "win": list(DEFAULT_WIN),
        "proper_hints": list(DEFAULT_PROPER_BRAND_HINTS),
    }
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(payload, f, allow_unicode=True, sort_keys=False)
    logger.info(f"keyword_palette: wrote default config to {CONFIG_PATH}")


def _load() -> dict:
    with _lock:
        try:
            _ensure_default_exists()
            with open(CONFIG_PATH, encoding="utf-8") as f:
                d = yaml.safe_load(f) or {}
        except Exception as e:
            logger.debug(f"keyword_palette: load failed ({e}); using defaults")
            d = {}
        return {
            "warning": [w.lower() for w in (d.get("warning") or DEFAULT_WARNING)],
            "win": [w.lower() for w in (d.get("win") or DEFAULT_WIN)],
            "proper_hints": [w.lower() for w in
                             (d.get("proper_hints") or DEFAULT_PROPER_BRAND_HINTS)],
        }


# --------------- classification ---------------

_NUMBER_RE = re.compile(r"\d")
_PROPER_RE = re.compile(r"^[A-ZА-ЯЁ][\w\-а-яёa-z]{2,}$", re.UNICODE)


def _norm(word: str) -> str:
    return re.sub(r"[^\wа-яё]+", "", (word or "").lower(), flags=re.UNICODE)


def _has_stem(word_norm: str, stems: list[str]) -> bool:
    if not word_norm or not stems:
        return False
    for s in stems:
        if not s:
            continue
        if word_norm.startswith(s):
            return True
    return False


def classify(word: str, *, lists: dict | None = None) -> str:
    """Return the semantic tag for `word`. See module docstring for tags."""
    if not word:
        return "plain"
    raw = word.strip()
    if not raw:
        return "plain"
    norm = _norm(raw)
    cfg = lists or _load()
    if norm and _NUMBER_RE.search(norm):
        return "number"
    # Brand / product hints from the curated list.
    if norm and norm in cfg.get("proper_hints", []):
        return "proper"
    # Warning / win semantic words.
    if _has_stem(norm, cfg.get("warning", [])):
        return "warning"
    if _has_stem(norm, cfg.get("win", [])):
        return "win"
    # Capital-letter heuristic — proper nouns the LLM produced.
    stripped = raw.strip("«»\"'.,!?:()[] ")
    if stripped and _PROPER_RE.match(stripped):
        # ALL-CAPS still counts as emphasis, not proper.
        letters = [c for c in stripped if c.isalpha()]
        if letters and not all(c == c.upper() for c in letters):
            return "proper"
    # ALL-CAPS / curated emphasis stems → "emphasis".
    letters = [c for c in raw if c.isalpha()]
    if len(letters) >= 3 and all(c == c.upper() for c in letters):
        return "emphasis"
    EMPHASIS_STEMS = (
        "никогда", "всегда", "только", "впервые", "именно",
        "забудь", "забудьте", "теперь", "сразу", "никто",
        "everyone", "never", "always", "only", "finally",
    )
    if any(norm.startswith(s) for s in EMPHASIS_STEMS):
        return "emphasis"
    return "plain"


def color_for(word: str, *, lists: dict | None = None) -> tuple[tuple, tuple | None]:
    """Return (text_color_rgba, capsule_rgba|None) for the classified word."""
    tag = classify(word, lists=lists)
    return COLORS.get(tag, COLORS["plain"])
