"""
Reveal Delay — pillar #7.

The main payoff (the answer to the open-loop / hook promise) MUST land
in the last ~30% of the script. If it leaks earlier, retention bleeds
out before the final beat and the loop-ending trick (BE) is wasted.

Detection: regex on "payoff markers" — short phrases that signal the
reveal. We find the *first* payoff index. If it's earlier than the
`PAYOFF_MIN_POSITION` fraction, we move the payoff sentence (and any
sentence introducing it) to the tail of the script.

Pure text logic. No LLM. Safe on any script.
"""
from __future__ import annotations

import re

from core.logger import logger


PAYOFF_MIN_POSITION = 0.65   # first payoff must be at or after 65% of beats

PAYOFF_MARKERS_RU = (
    r"вот\s+почему",
    r"именно\s+поэтому",
    r"ответ\s+(в\s+том|прост|оказался)",
    r"решение\s+(в|оказалось)",
    r"секрет\s+в\s+том",
    r"всё\s+потому",
    r"оказалось,?\s+что",
    r"правда\s+в\s+том",
    r"финал[ьн]\w*\s+(ответ|вывод)",
    r"в\s+итоге\s+(оказалось|выяснилось)",
)
PAYOFF_MARKERS_EN = (
    r"that'?s\s+why",
    r"the\s+answer\s+is",
    r"the\s+truth\s+is",
    r"turns\s+out",
    r"the\s+secret\s+is",
    r"it\s+turned\s+out",
    r"because\s+of\s+this",
    r"the\s+real\s+reason",
)
_PAYOFF_RE = re.compile(
    "|".join(PAYOFF_MARKERS_RU + PAYOFF_MARKERS_EN),
    re.IGNORECASE | re.UNICODE,
)


def _split_beats(script: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", (script or "").strip()) if s.strip()]


def find_payoff_index(beats: list[str]) -> int:
    """Return index of first beat containing a payoff marker, or -1."""
    for i, b in enumerate(beats):
        if _PAYOFF_RE.search(b):
            return i
    return -1


def validate(script: str) -> tuple[bool, dict]:
    """Return (is_ok, info_dict). info has 'payoff_idx', 'position', 'n_beats'."""
    beats = _split_beats(script or "")
    n = len(beats)
    if n < 3:
        return True, {"payoff_idx": -1, "position": None, "n_beats": n, "reason": "too_short"}
    idx = find_payoff_index(beats)
    if idx == -1:
        return False, {"payoff_idx": -1, "position": None, "n_beats": n, "reason": "no_payoff"}
    pos = idx / max(1, n - 1)
    return pos >= PAYOFF_MIN_POSITION, {
        "payoff_idx": idx, "position": round(pos, 2), "n_beats": n,
        "reason": "leaked_early" if pos < PAYOFF_MIN_POSITION else "ok",
    }


def fix(script: str) -> tuple[str, bool, dict]:
    """Reorder beats so the payoff lands in the last 30%.

    Strategy: if payoff exists but leaks early, move that beat (+ optional
    setup beat right before it) to the end. If no payoff at all, return
    script unchanged with `changed=False` and let the regenerator decide.
    """
    beats = _split_beats(script or "")
    info = {"action": "noop"}
    if len(beats) < 3:
        return script, False, info
    ok, vinfo = validate(script)
    info.update(vinfo)
    if ok:
        return script, False, info
    if vinfo.get("payoff_idx", -1) == -1:
        info["action"] = "needs_regeneration"
        return script, False, info
    idx = vinfo["payoff_idx"]
    payoff = beats.pop(idx)
    # Preserve any CTA-looking last beat (avoid pushing payoff AFTER the CTA).
    # Heuristic: last beat with '?' or words like 'подпишись', 'subscribe',
    # 'комментар' is the CTA.
    cta_marker = re.compile(r"(подпишись|подписывайся|subscribe|комментар|coment)", re.I)
    insert_pos = len(beats)
    if beats and cta_marker.search(beats[-1]):
        insert_pos = len(beats) - 1
    beats.insert(insert_pos, payoff)
    new_script = " ".join(beats)
    info["action"] = "moved_payoff_to_tail"
    info["new_payoff_idx"] = insert_pos
    logger.info(
        f"reveal_delay: moved payoff from beat {idx} → {insert_pos} "
        f"(was leaking at {vinfo.get('position')})"
    )
    return new_script, True, info


def prompt_fragment() -> str:
    return (
        "\n\n[REVEAL DELAY]\n"
        "Главный ответ / разгадка / payoff на открытую в hook петлю "
        "ДОЛЖЕН прозвучать ТОЛЬКО в последних 25-30% скрипта. "
        "Не сливай 'почему' и 'ответ' в первой половине — это убивает удержание. "
        "Маркеры payoff'а: 'Вот почему…', 'Именно поэтому…', 'Ответ оказался…', "
        "'Правда в том, что…' — используй их в финальном beat."
    )
