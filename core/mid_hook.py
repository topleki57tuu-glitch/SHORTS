"""
Mid-hook reset (DG).

For Shorts ≥25s, viewers re-evaluate around the 8-12s mark. A second
hook ("reset phrase") in that window — short, intriguing, promising
the next 15s are even better — recovers a meaningful slice of would-be
swipers.

Two paths:
  1. **Prompt-side**: inject a directive so the LLM produces a reset
     phrase organically.
  2. **Post-detect**: if the generated script lacks a reset phrase
     between 6-14s of audio time, optionally call the LLM once to
     synthesize one and splice it in. Off by default (saves 1 LLM call
     per video; the prompt-side hint usually suffices).

This is structural; sits next to `cliffhanger.py` (DD) but DD spreads
mini-zacepkas across the whole video, while DG places ONE high-impact
reset at the 8-second danger zone.
"""
from __future__ import annotations

import re

from core.logger import logger


RESET_PATTERNS_RU = (
    r"\bподожди\b",
    r"\bстоп\b",
    r"\bвот что (?:ещё |самое )интересн",
    r"\bно главное (?:ещё )?впереди\b",
    r"\bдержись\b",
    r"\bдальше будет интересн",
    r"\bдо конца ролика\b",
    r"\bне (?:переключай|пропусти)\b",
)
RESET_PATTERNS_EN = (
    r"\bwait\b",
    r"\bstay with me\b",
    r"\bhere's the kicker\b",
    r"\bdon't (?:skip|leave|stop)\b",
    r"\bbut here's where\b",
)
_RE_RU = re.compile("|".join(RESET_PATTERNS_RU), re.IGNORECASE | re.UNICODE)
_RE_EN = re.compile("|".join(RESET_PATTERNS_EN), re.IGNORECASE)


MIN_DURATION_FOR_RESET = 22.0
RESET_TARGET_S = 8.0


def has_reset(script: str) -> bool:
    if not script:
        return False
    return bool(_RE_RU.search(script) or _RE_EN.search(script))


def prompt_fragment(target_duration_s: float = 30.0) -> str:
    if target_duration_s < MIN_DURATION_FOR_RESET:
        return ""
    return (
        "\n\n[MID-HOOK RESET — обязательно]\n"
        f"Примерно на {RESET_TARGET_S:.0f}-й секунде вставь короткую "
        "(5-9 слов) reset-фразу, которая ловит внимание заново и обещает, "
        "что дальше будет ещё интереснее. Примеры:\n"
        "  - 'Подожди, сейчас будет самое важное.'\n"
        "  - 'Но главное ещё впереди — держись.'\n"
        "  - 'И вот что они забывают сказать.'\n"
        "  - 'Стоп. Самый интересный момент — дальше.'\n"
        "Без этой фразы зрители ливают именно на 8-12-й секунде."
    )


def find_reset_position(words: list[dict],
                         target_s: float = RESET_TARGET_S) -> int | None:
    """Return the word-index closest to `target_s` (for splicing)."""
    if not words:
        return None
    best_i, best_delta = None, 1e9
    for i, w in enumerate(words):
        try:
            t = float(w.get("start", 0.0))
        except (TypeError, ValueError):
            continue
        if abs(t - target_s) < best_delta:
            best_delta = abs(t - target_s)
            best_i = i
    return best_i


def validate(script: str, *, target_duration_s: float = 30.0) -> dict:
    if target_duration_s < MIN_DURATION_FOR_RESET:
        return {"required": False, "ok": True, "found": False}
    found = has_reset(script)
    return {"required": True, "ok": found, "found": found}


def log_validation(script: str, *, target_duration_s: float = 30.0) -> None:
    r = validate(script, target_duration_s=target_duration_s)
    if r["required"] and not r["ok"]:
        logger.warning(
            "mid_hook: no reset phrase detected — "
            "viewers likely to bail at the 8-12s mark"
        )
    elif r["required"]:
        logger.info("mid_hook: reset phrase detected")
