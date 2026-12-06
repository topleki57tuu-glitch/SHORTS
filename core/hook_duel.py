"""
Hook Duel — generate N hook candidates from DIFFERENT formulas, score each
with the hook_judge, pick the highest-scoring one and splice it into the
final script.

This is a layer on top of the existing single-shot pipeline:

    [generator -> single script with default hook]
    [hook_duel -> N parallel hook candidates from N different formulas]
    [judge each -> pick winner -> splice as first sentence]

The duel both *raises floor quality* (we never ship the worst of N) and
*accumulates per-formula learning* — every candidate's score is logged to
`data/hook_duel_log.yaml` for retrospective analysis and to feed into
future formula-weight refreshes.

All operations are fail-open: any error returns the original script
unchanged so a duel outage never blocks a render.
"""
from __future__ import annotations

import asyncio
import random
import re
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from core.llm_service import llm_service
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "data" / "hook_duel_log.yaml"
_lock = threading.Lock()

DEFAULT_N = 2
MAX_HOOK_WORDS = 14

_REWRITE_SYSTEM = (
    "Ты — редактор YouTube Shorts. Пишешь ОДНО первое предложение (hook) "
    "для ролика. Hook <= 12 слов, паттерн-интерапт, конкретика "
    "(цифра/имя/противопоставление), open loop. Ответ — только сама фраза, "
    "без кавычек и пояснений."
)


def _load_log() -> dict:
    if not LOG_PATH.exists():
        return {"duels": []}
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            d = yaml.safe_load(f) or {}
        d.setdefault("duels", [])
        return d
    except Exception as e:
        logger.warning(f"hook_duel: log load failed ({e})")
        return {"duels": []}


def _save_log(d: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Cap at last 500 duels — keeps the file small.
    if len(d.get("duels") or []) > 500:
        d["duels"] = d["duels"][-500:]
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False)


def _record(video_id: int | None, candidates: list[dict], winner_idx: int) -> None:
    try:
        with _lock:
            d = _load_log()
            d["duels"].append({
                "ts": int(time.time()),
                "video_id": video_id,
                "winner_idx": winner_idx,
                "candidates": [
                    {
                        "formula_id": c.get("formula_id"),
                        "hook": c.get("hook", "")[:200],
                        "score": c.get("score", 0.0),
                    }
                    for c in candidates
                ],
            })
            _save_log(d)
    except Exception as e:
        logger.debug(f"hook_duel: log record failed ({e})")


def _pick_distinct_formulas(n: int) -> list[dict]:
    """Pick n DISTINCT formulas, biased by historical performance."""
    try:
        from core.hook_formulas import FORMULAS, pick_formula
    except Exception:
        return []
    n = max(1, min(n, len(FORMULAS)))
    picked: list[dict] = []
    seen: set[str] = set()
    # Try weighted picks first (preserves bias toward good performers).
    for _ in range(n * 4):
        if len(picked) >= n:
            break
        try:
            f = pick_formula()
        except Exception:
            f = random.choice(FORMULAS)
        fid = f.get("id")
        if fid and fid not in seen:
            picked.append(f)
            seen.add(fid)
    # Fill any remaining slots with random distinct formulas.
    if len(picked) < n:
        rest = [f for f in FORMULAS if f.get("id") not in seen]
        random.shuffle(rest)
        picked.extend(rest[: n - len(picked)])
    return picked[:n]


async def _generate_one_hook(topic: str, formula: dict) -> str:
    """Ask LLM for a single hook line shaped by `formula`."""
    examples = "\n".join(f"  - {e}" for e in (formula.get("examples") or [])[:2])
    prompt = (
        f"Тема ролика: {topic or '(не указана)'}\n"
        f"Формула хука: «{formula.get('name','')}»\n"
        f"Шаблон: {formula.get('template','')}\n"
        f"Примеры стиля (не копируй):\n{examples}\n\n"
        "Напиши ОДНО первое предложение ролика (<= 12 слов):"
    )
    try:
        raw = await llm_service.generate(prompt, _REWRITE_SYSTEM)
    except Exception as e:
        logger.debug(f"hook_duel: gen failed ({e})")
        return ""
    line = (raw or "").strip().strip("«»\"' ").splitlines()[0] if raw else ""
    if not line:
        return ""
    if len(line.split()) > MAX_HOOK_WORDS + 6:
        return ""
    if not re.search(r"[.!?]$", line):
        line += "."
    return line


async def duel(
    topic: str,
    *,
    n: int = DEFAULT_N,
    video_id: int | None = None,
) -> dict[str, Any] | None:
    """Run the duel. Returns winning candidate dict or None on full failure.

    Result shape:
      {"hook": str, "formula_id": str, "score": float, "candidates": [...]}
    """
    if n < 2:
        return None
    formulas = _pick_distinct_formulas(n)
    if len(formulas) < 2:
        return None

    # Generate hooks in parallel.
    hooks_raw = await asyncio.gather(
        *(_generate_one_hook(topic, f) for f in formulas),
        return_exceptions=True,
    )
    pairs: list[tuple[dict, str]] = []
    for f, h in zip(formulas, hooks_raw):
        if isinstance(h, Exception):
            continue
        if h and h.strip():
            pairs.append((f, h.strip()))
    if not pairs:
        return None

    # Score each.
    try:
        from core.hook_judge import score_hook
    except Exception:
        # Score-less fallback: pick first non-empty candidate.
        f, h = pairs[0]
        out = {"hook": h, "formula_id": f.get("id"), "score": 0.0,
               "candidates": [{"formula_id": f.get("id"), "hook": h, "score": 0.0}]}
        _record(video_id, out["candidates"], 0)
        return out

    scores = await asyncio.gather(
        *(score_hook(h) for _, h in pairs), return_exceptions=True,
    )
    candidates: list[dict] = []
    for (f, h), s in zip(pairs, scores):
        avg = 0.0
        if isinstance(s, dict) and s.get("ok"):
            avg = float(s.get("avg") or 0.0)
        candidates.append({
            "formula_id": f.get("id"),
            "formula_name": f.get("name"),
            "hook": h,
            "score": avg,
        })
    if not candidates:
        return None

    winner_idx = max(range(len(candidates)), key=lambda i: candidates[i]["score"])
    winner = candidates[winner_idx]
    _record(video_id, candidates, winner_idx)
    logger.info(
        f"hook_duel: winner formula='{winner['formula_id']}' score={winner['score']} "
        f"out of {len(candidates)} candidates"
    )
    return {
        "hook": winner["hook"],
        "formula_id": winner["formula_id"],
        "score": winner["score"],
        "candidates": candidates,
        "winner_idx": winner_idx,
    }


def splice_hook(script: str, new_hook: str) -> str:
    """Replace the first sentence of `script` with `new_hook`."""
    if not script or not new_hook:
        return script
    sents = re.split(r"(?<=[.!?])\s+", script.strip(), maxsplit=1)
    rest = sents[1] if len(sents) > 1 else ""
    return f"{new_hook} {rest}".strip()


async def duel_and_splice(
    script: str,
    *,
    topic: str = "",
    n: int = DEFAULT_N,
    video_id: int | None = None,
) -> tuple[str, dict | None]:
    """Run duel; if a winner emerges, splice it. Returns (script, winner|None)."""
    try:
        winner = await duel(topic, n=n, video_id=video_id)
    except Exception as e:
        logger.warning(f"hook_duel: duel failed ({e})")
        return script, None
    if not winner:
        return script, None
    return splice_hook(script, winner["hook"]), winner
