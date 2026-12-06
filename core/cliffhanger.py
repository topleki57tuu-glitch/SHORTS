"""
Cliffhanger injector (DD).

Mid-roll bail (~40-60% of the video) is the second-biggest retention
sink after the 0-2s hook. The cure is a *promise of imminent payoff*
inserted at fixed intervals — every 7-10 seconds the LLM teases what
comes next ("но это не главное...", "а дальше я расскажу как...").

This module is pure prompt-engineering: it adds a directive to the
generator's system prompt forcing the LLM to insert N cliffhanger
phrases at roughly the right narrative positions. Post-check counts
how many actually made it into the script (regex) and logs a warning
if 0 found.

No LLM cost beyond the existing generation call.
"""
from __future__ import annotations

import re

from core.logger import logger


CLIFFHANGER_PATTERNS_RU = (
    r"\bно (?:это )?ещё не всё\b",
    r"\bи это ещё не\b",
    r"\bно главное\b",
    r"\bно (?:дальше|потом)\b",
    r"\bа (?:дальше|потом|сейчас)\b",
    r"\bподожди\b",
    r"\bсейчас будет\b",
    r"\bчерез секунду\b",
    r"\bвторое (?:даже )?важнее\b",
    r"\bно есть нюанс\b",
)
CLIFFHANGER_PATTERNS_EN = (
    r"\bwait, there's more\b",
    r"\bbut here's the thing\b",
    r"\bbut wait\b",
    r"\band then\b",
    r"\bthe twist is\b",
    r"\bbut the real\b",
)
_RE_RU = re.compile("|".join(CLIFFHANGER_PATTERNS_RU), re.IGNORECASE | re.UNICODE)
_RE_EN = re.compile("|".join(CLIFFHANGER_PATTERNS_EN), re.IGNORECASE)


def count_cliffhangers(script: str) -> int:
    """Return how many cliffhanger phrases appear in the script."""
    if not script:
        return 0
    return len(_RE_RU.findall(script)) + len(_RE_EN.findall(script))


def prompt_fragment(target_duration_s: float = 30.0,
                    spacing_s: float = 7.0) -> str:
    """Inject a directive into the LLM system prompt.

    The number of cliffhangers scales with target duration. ~30s video
    -> 2 cliffhangers, ~60s -> 4. Below 20s the module returns empty
    (one hook is enough).
    """
    if target_duration_s < 20:
        return ""
    n = max(2, min(5, int(round(target_duration_s / spacing_s)) - 1))
    return (
        "\n\n[CLIFFHANGER STRUCTURE — обязательно]\n"
        f"В сценарии должно быть {n} мини-зацепок (cliffhanger'ов), "
        "каждая обещает что-то интересное в следующих секундах:\n"
        "  - 'но это не главное...'\n"
        "  - 'и сейчас будет самое интересное'\n"
        "  - 'но через секунду я покажу...'\n"
        "  - 'второе даже важнее'\n"
        "  - 'а дальше — поворот'\n"
        f"Распредели их ПРИМЕРНО каждые {spacing_s:.0f} секунд по тексту, "
        "не подряд. Без зацепок зритель ливает в середине ролика."
    )


def validate(script: str, *, target_duration_s: float = 30.0,
             spacing_s: float = 7.0) -> dict:
    """Post-generation check. Returns {'ok', 'count', 'expected'}."""
    expected = max(2, min(5, int(round(target_duration_s / spacing_s)) - 1))
    if target_duration_s < 20:
        expected = 0
    found = count_cliffhangers(script)
    return {
        "ok": found >= max(1, expected - 1),
        "count": found,
        "expected": expected,
    }


def log_validation(script: str, *, target_duration_s: float = 30.0) -> None:
    r = validate(script, target_duration_s=target_duration_s)
    if not r["ok"] and r["expected"] > 0:
        logger.warning(
            f"cliffhanger: only {r['count']}/{r['expected']} cliffhangers "
            f"found — mid-roll retention at risk"
        )
    else:
        logger.info(
            f"cliffhanger: {r['count']}/{r['expected']} phrases present"
        )
