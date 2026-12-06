"""
Micro Conflicts — pillar #5.

Insert short tension connectors at beat boundaries that already feel
"flat" (i.e., neighbouring beats are pure exposition without any
contrast/disclaimer/twist word). Goal: every 4-6 seconds the viewer's
brain registers a fresh "but" → attention spike.

Inserts max `MAX_INJECTIONS_PER_VIDEO` connectors. Always pure-text,
no LLM. Language-detected (RU/EN) pool.
"""
from __future__ import annotations

import random
import re

from core.logger import logger


MAX_INJECTIONS_PER_VIDEO = 3
MIN_GAP_BEATS = 2  # never insert two in adjacent gaps

CONNECTORS_RU = (
    "Но вот подвох:",
    "А теперь самое странное:",
    "Казалось бы — но нет.",
    "И тут стоп —",
    "Вот тут начинается интересное:",
    "И вот в чём фокус:",
    "Только это ещё не всё.",
    "Но дальше — ещё лучше.",
)
CONNECTORS_EN = (
    "But here's the catch:",
    "Now here's the weird part:",
    "Seems obvious — but no.",
    "Wait — stop right there.",
    "Here's where it gets interesting:",
    "The twist:",
    "And it gets better.",
)

# Words that already indicate tension/contrast — if a beat already has
# any, we skip injecting around it.
_TENSION_MARKERS = re.compile(
    r"\b(но|однако|зато|стоп|подвох|неожиданно|вдруг|but|however|wait|"
    r"twist|catch|surprise|stop)\b",
    re.IGNORECASE | re.UNICODE,
)


def _is_russian(text: str) -> bool:
    sample = (text or "")[:200]
    cyr = sum(1 for ch in sample if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    return cyr >= max(5, len(sample) * 0.1)


def split_beats(script: str) -> list[str]:
    """Sentence-segment a script. Used for both detection and insertion."""
    if not script:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", script.strip()) if s.strip()]


def find_flat_gaps(beats: list[str]) -> list[int]:
    """Return indices i where beats[i] and beats[i+1] are both 'flat'.

    A gap index `i` means: micro-conflict would be inserted BEFORE beats[i+1].
    """
    gaps: list[int] = []
    for i in range(len(beats) - 1):
        a, b = beats[i], beats[i + 1]
        if _TENSION_MARKERS.search(a) or _TENSION_MARKERS.search(b):
            continue
        # Need both beats to be substantial (not 1-2 words).
        if len(a.split()) < 4 or len(b.split()) < 4:
            continue
        gaps.append(i)
    return gaps


def inject(
    script: str, *,
    max_injections: int = MAX_INJECTIONS_PER_VIDEO,
    rng: random.Random | None = None,
) -> tuple[str, int]:
    """Return (new_script, n_injected)."""
    if not script:
        return script, 0
    beats = split_beats(script)
    if len(beats) < 3:
        return script, 0
    gaps = find_flat_gaps(beats)
    if not gaps:
        return script, 0
    r = rng or random
    pool = CONNECTORS_RU if _is_russian(script) else CONNECTORS_EN
    used_pool = list(pool)
    r.shuffle(used_pool)
    # Pick gaps with MIN_GAP_BEATS spacing, preferring middle of the script.
    target_zone = (len(beats) // 4, max(len(beats) - 2, len(beats) // 4 + 1))
    preferred = [g for g in gaps if target_zone[0] <= g <= target_zone[1]]
    candidate_order = preferred + [g for g in gaps if g not in preferred]
    chosen: list[int] = []
    for g in candidate_order:
        if all(abs(g - x) >= MIN_GAP_BEATS for x in chosen):
            chosen.append(g)
            if len(chosen) >= max_injections:
                break
    if not chosen:
        return script, 0
    # Build new beats list — insert connectors as standalone short sentences
    # before the chosen "right-hand" beat (beats[g + 1]).
    out: list[str] = []
    connectors_for_chosen = used_pool[: len(chosen)]
    insert_after = set(chosen)
    ci = 0
    for i, beat in enumerate(beats):
        out.append(beat)
        if i in insert_after and ci < len(connectors_for_chosen):
            out.append(connectors_for_chosen[ci])
            ci += 1
    new_script = " ".join(out)
    logger.info(
        f"micro_conflicts: injected {ci} connector(s) "
        f"at beat indices {sorted(chosen)}"
    )
    return new_script, ci


def prompt_fragment() -> str:
    return (
        "\n\n[MICRO CONFLICTS]\n"
        "Каждые 4-6 секунд скрипта должна быть короткая фраза-контраст "
        "('Но вот подвох:', 'Казалось бы — но нет.', 'А теперь самое странное:'), "
        "которая ломает монотонность. Минимум 2 таких микро-конфликта в ролике."
    )
