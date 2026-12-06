"""
Genre-aware voice selection for Gemini TTS.

Replaces the previous "uniform random from VOICE_POOL" with a weighted
pick that reflects the script's tone. Different voices land differently
on different content:

  - educational / historical / facts  -> calm, authoritative (Kore, Charon)
  - mystery / horror / shocking       -> deeper, dramatic   (Charon, Aoede)
  - comedy / wow / energetic          -> upbeat, bright     (Puck, Leda, Zephyr)
  - corporate / tech                  -> clear, neutral     (Kore, Orus)

Falls back gracefully:
  - Unknown format / hook -> uniform random over the configured pool.
  - Voice not in pool      -> still returned (Gemini supports it directly).
  - Disabled rotation      -> always returns settings.GEMINI_VOICE.

This module has zero LLM/API calls; safe to invoke on every render.
"""
from __future__ import annotations

import random
from typing import Optional

from config import settings


# Voices indexed by tone tag — entries can repeat in multiple buckets
# because some voices fit several moods.
_TONE_VOICES: dict[str, list[str]] = {
    "calm":      ["Kore", "Charon", "Orus"],
    "dramatic":  ["Charon", "Aoede"],
    "upbeat":    ["Puck", "Leda", "Zephyr"],
    "neutral":   ["Kore", "Orus"],
}


def _format_tone(format_type: str) -> str:
    f = (format_type or "").lower()
    if any(k in f for k in ("educational", "historical", "documentary", "tutorial")):
        return "calm"
    if any(k in f for k in ("horror", "mystery", "shocking", "thriller")):
        return "dramatic"
    if any(k in f for k in ("comedy", "fun", "wow", "vlog")):
        return "upbeat"
    if any(k in f for k in ("corporate", "tech", "news")):
        return "neutral"
    return ""


def _hook_tone(hook_style: str) -> str:
    h = (hook_style or "").lower()
    if any(k in h for k in ("curiosity", "open_loop", "fact")):
        return "calm"
    if any(k in h for k in ("counter_intuitive", "shocking", "twist")):
        return "dramatic"
    if any(k in h for k in ("personal_fail", "story", "emotional")):
        return "upbeat"
    return ""


def pick_voice(
    *,
    format_type: Optional[str] = None,
    hook_style: Optional[str] = None,
    rng: Optional[random.Random] = None,
) -> str:
    """Return a Gemini voice name appropriate for the given metadata.

    Both `format_type` and `hook_style` are optional. When neither maps to
    a known tone we fall back to a uniform draw from `GEMINI_VOICE_POOL`.
    """
    pool = list(getattr(settings, "GEMINI_VOICE_POOL", []) or [])
    fixed = getattr(settings, "GEMINI_VOICE", "Kore")
    if not getattr(settings, "VOICE_ROTATE", True) or not pool:
        return fixed

    rng = rng or random
    # Combine tone hints; prefer format over hook when both present.
    tone = _format_tone(format_type or "") or _hook_tone(hook_style or "")
    if tone and tone in _TONE_VOICES:
        # Restrict candidates to voices ALSO in the configured pool, so the
        # operator can disable a voice globally and we'll respect that.
        candidates = [v for v in _TONE_VOICES[tone] if v in pool]
        if candidates:
            return rng.choice(candidates)

    # No tone match -> uniform from pool.
    return rng.choice(pool)
