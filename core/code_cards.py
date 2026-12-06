"""
Carbon-style code-card proposal & persistence layer.

For IT/programming Shorts the LLM is asked, in a SECOND pass after the
main script is finalised, to surface 0-3 short code snippets that make
the spoken content concrete. Each card carries:

    {
      "lang":   "python",
      "code":   "for i, item in enumerate(items):\\n    print(i, item)",
      "anchor": "используй enumerate"
    }

``anchor`` is a phrase from the script — usually 2-4 words — that the
pipeline later resolves to a timestamp via the TTS sidecar (or
Whisper output) so the card pops on screen exactly when the narrator
mentions the corresponding line.

Persisted as ``output/audio/video_<id>.code_cards.json`` next to the
audio + word-timing sidecars so the resume path can detect & replay.

Gated behind ``CODE_CARDS_ENABLED`` so the legacy non-IT pipeline keeps
zero new tokens spent until operators flip the switch.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from config import settings
from core.llm_json import loads_lenient
from core.llm_service import llm_service
from core.logger import logger


# Hard caps so a runaway LLM can't put a 50-line snippet on a 30s Short.
MAX_CARDS = 3
MAX_LINES_PER_CARD = 8
MAX_CHARS_PER_LINE = 60


SYSTEM_PROMPT = (
    "You extract code-card overlays for short-form video scripts about "
    "programming. For each card, return: a Pygments-compatible language id, "
    "a SHORT code snippet (≤8 lines, ≤60 chars per line), and an `anchor` — "
    "a 2-5 WORD VERBATIM SUBSTRING of the narration script where the card "
    "should appear on screen. Output JSON only — an array of objects "
    "{lang, code, anchor}. Empty array [] is valid when the script doesn't "
    "warrant code overlays."
)


def cards_sidecar_path(video_id: int, audio_dir: Path | None = None) -> Path:
    """Return ``output/audio/video_<id>.code_cards.json``.

    Co-located with the audio + word-timing sidecars so all per-video
    artefacts cluster in one place; resume / cleanup logic stays simple.
    """
    base = audio_dir or (Path(settings.PROJECT_ROOT) / "output" / "audio")
    return base / f"video_{video_id}.code_cards.json"


def _truncate_card(card: dict) -> dict | None:
    """Validate + clamp a single card dict. Returns None on garbage."""
    lang = (card.get("lang") or "").strip().lower()
    code = (card.get("code") or "").rstrip("\n")
    anchor = (card.get("anchor") or "").strip()
    if not (lang and code and anchor):
        return None
    if not (3 <= len(anchor) <= 80):
        return None
    # Clamp dimensions.
    lines = code.split("\n")[:MAX_LINES_PER_CARD]
    lines = [ln[:MAX_CHARS_PER_LINE] for ln in lines]
    code = "\n".join(lines)
    return {"lang": lang, "code": code, "anchor": anchor}


async def propose_code_cards(
    topic: str, script: str, *, max_cards: int = MAX_CARDS
) -> list[dict]:
    """LLM call that returns 0..max_cards validated card dicts.

    Cheap (~200-400 output tokens). Failures are silent — an empty
    list is the legit "no cards needed" response, and we'd rather
    skip cards than poison the pipeline with bad ones.
    """
    if not getattr(settings, "CODE_CARDS_ENABLED", False):
        return []
    if not script.strip():
        return []
    prompt = (
        f"Topic: {topic}\n\n"
        f"Narration script:\n{script[:1600]}\n\n"
        f"Return up to {max_cards} code cards relevant to THIS script. "
        f"Each anchor MUST be a verbatim substring of the script above. "
        f"If the script is generic / non-technical, return [] ."
    )
    try:
        raw = await llm_service.generate(prompt, SYSTEM_PROMPT)
        arr = loads_lenient(raw, default=[])
        if not isinstance(arr, list):
            return []
        out: list[dict] = []
        for raw_card in arr[:max_cards]:
            if not isinstance(raw_card, dict):
                continue
            card = _truncate_card(raw_card)
            if not card:
                continue
            # Anchor must actually occur in the script (case-insensitive).
            if card["anchor"].lower() not in script.lower():
                logger.debug(
                    f"code_cards: dropping card — anchor {card['anchor']!r} "
                    f"not found verbatim in script"
                )
                continue
            out.append(card)
        if out:
            logger.info(f"code_cards: proposed {len(out)} cards (langs={[c['lang'] for c in out]})")
        return out
    except Exception as e:
        logger.warning(f"code_cards: propose failed ({e}); returning []")
        return []


def write_sidecar(video_id: int, cards: list[dict]) -> Path | None:
    """Persist cards to ``video_<id>.code_cards.json``. No-op if empty."""
    if not cards:
        return None
    p = cards_sidecar_path(video_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"cards": cards}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info(f"code_cards: wrote {len(cards)} cards to {p.name}")
    return p


def load_sidecar(video_id: int) -> list[dict]:
    """Read cards back; returns [] if missing or malformed."""
    p = cards_sidecar_path(video_id)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        cards = data.get("cards") if isinstance(data, dict) else data
        return [c for c in (cards or []) if isinstance(c, dict)] or []
    except Exception as e:
        logger.warning(f"code_cards: cannot read {p.name} ({e})")
        return []


def resolve_anchor_to_time(
    anchor: str, words: list[dict], *, default_dur_s: float = 4.5,
) -> tuple[float, float] | None:
    """Map an ``anchor`` phrase to ``(start_s, end_s)`` using word timings.

    Strategy:
      1. Tokenise anchor into lowercase words.
      2. Slide a same-length window over ``words`` (which carry start/end
         times from the TTS sidecar / Whisper).
      3. Match by lowercase prefix-equality (forgives punctuation +
         morphology a tiny bit — Russian has lots of suffix variation).
      4. The card's window starts at the END of the matched phrase
         (right when the narrator finishes saying it) and lasts
         ``default_dur_s``.

    Returns None if no good match — caller should silently skip the
    card rather than guess a position.
    """
    if not anchor or not words:
        return None
    needle = [w.strip(".,!?;:«»\"'()").lower() for w in anchor.split() if w.strip()]
    if not needle:
        return None
    haystack = [
        (w["word"].strip(".,!?;:«»\"'()").lower(), float(w["start"]), float(w["end"]))
        for w in words
        if w.get("word")
    ]
    n_h = len(haystack)
    n_n = len(needle)
    if n_n > n_h:
        return None

    def _matches(a: str, b: str) -> bool:
        # Prefix match — forgives one trailing letter (suffix forms),
        # but requires at least 3 leading chars to agree.
        if a == b:
            return True
        if len(a) >= 3 and len(b) >= 3 and a[:3] == b[:3]:
            return abs(len(a) - len(b)) <= 3
        return False

    best_idx = -1
    best_hits = 0
    for i in range(n_h - n_n + 1):
        hits = sum(1 for j in range(n_n) if _matches(haystack[i + j][0], needle[j]))
        if hits > best_hits:
            best_hits = hits
            best_idx = i
    # Need at least half of the needle words to agree.
    if best_idx < 0 or best_hits < max(1, (n_n + 1) // 2):
        return None
    end_word = haystack[best_idx + n_n - 1]
    start_s = float(end_word[2])
    return (start_s, start_s + float(default_dur_s))
