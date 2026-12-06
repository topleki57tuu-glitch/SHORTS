"""
Lightweight semantic mismatch filter for stock-video search results.

Pexels & Pixabay are keyword-tag indexes — they don't understand context.
Search for ``Python programming`` and Pexels happily returns a clip
tagged ``[python, reptile, snake, nature]`` because the *word* matches.
The same hazard applies to other dev tech with natural-language collisions:

  - Python  → snake / reptile / wildlife
  - Java    → coffee / drink / cup
  - Ruby    → gem / jewellery / mineral
  - Rust    → metal / iron / corrosion
  - Swift   → bird / wildlife
  - Go      → traffic light / board game

When the search query contains one of those words AND the result's tags
overlap the "forbidden context" set, we skip it and try the next
candidate. This is a CLIP-relevance scoring substitute that ships
TODAY with no extra dependencies; the full ML solution can come later
if the heuristic proves insufficient.

Returns False (no mismatch) by default for any query word we don't
have an explicit disambiguation rule for — better to risk an
occasional off-topic clip than to over-filter and leave scenes blank.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Iterable

import yaml

from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = _ROOT / "data" / "stock_filter.yaml"

_lock = threading.Lock()
_cache: dict | None = None


# Bundled defaults so the filter works the moment the module is imported
# — extending it is a YAML one-liner, no code touch needed.
DEFAULT_RULES: dict[str, list[str]] = {
    "python":      ["snake", "snakes", "reptile", "reptiles", "wildlife",
                    "animal", "animals", "nature", "anaconda", "boa", "cobra"],
    "java":        ["coffee", "espresso", "cup", "mug", "cafe", "drink",
                    "beverage", "barista", "latte", "cappuccino"],
    "ruby":        ["gem", "gems", "gemstone", "jewel", "jewellery",
                    "jewelry", "stone", "mineral", "ring", "necklace"],
    "rust":        ["metal", "iron", "corrosion", "old", "rusty",
                    "rusted", "abandoned", "decay"],
    "swift":       ["bird", "birds", "wildlife", "nature", "flight",
                    "flying"],
    "go":          ["traffic", "light", "lights", "signal", "board",
                    "game", "stones", "stop"],
    "kotlin":      ["island", "russia", "kotlin-island"],
    "scala":       ["staircase", "stairs", "step", "steps", "italy"],
    "perl":        ["pearl", "pearls", "necklace", "ocean", "shell"],
    "node":        ["tree", "branch", "neuron", "brain", "synapse"],
    # Generic IT helpers — when the LLM dropped specific qualifiers and
    # left "code"/"coding" naked, we still want to skip music/sheet hits.
    "code":        ["dna", "morse", "barcode", "secret-agent"],
}


def _load() -> dict:
    """Read user-extensible YAML rules; merge over defaults. Cached."""
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        merged: dict[str, list[str]] = {
            k.lower(): [t.lower() for t in v]
            for k, v in DEFAULT_RULES.items()
        }
        if CONFIG_PATH.exists():
            try:
                data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
                for k, v in (data.get("rules") or {}).items():
                    if not isinstance(v, list):
                        continue
                    merged.setdefault(k.lower(), [])
                    for t in v:
                        if isinstance(t, str):
                            merged[k.lower()].append(t.lower())
            except Exception as e:
                logger.debug(f"stock_filter: YAML overlay failed ({e}); using defaults")
        _cache = merged
        return _cache


def reset_cache() -> None:
    """Test hook — drop the in-process YAML cache so monkeypatches stick."""
    global _cache
    with _lock:
        _cache = None


_WORD_RE = re.compile(r"[A-Za-z]+", re.UNICODE)


def _tokenize(s: str | Iterable[str]) -> set[str]:
    """Lower-case words extracted from a string OR iterable of strings."""
    if isinstance(s, str):
        return {m.group(0).lower() for m in _WORD_RE.finditer(s)}
    out: set[str] = set()
    for item in s or ():
        if not isinstance(item, str):
            continue
        out |= {m.group(0).lower() for m in _WORD_RE.finditer(item)}
    return out


def is_semantic_mismatch(
    query: str,
    tags: str | Iterable[str] | None,
    *,
    min_forbidden_hits: int = 1,
) -> bool:
    """Return True if ``tags`` look like an off-topic match for ``query``.

    Logic:
      1. Tokenise the query, keep only words that appear in our
         disambiguation rules. (Most queries — ``developer working on
         laptop`` — have no rules and return False immediately.)
      2. For each ruled word, count how many of its forbidden tags
         appear in the result's tag set.
      3. If any rule's count ≥ ``min_forbidden_hits``, the result is
         a mismatch.
    """
    if not query or tags is None:
        return False
    rules = _load()
    q_words = _tokenize(query)
    triggered = q_words & rules.keys()
    if not triggered:
        return False
    tag_words = _tokenize(tags)
    if not tag_words:
        return False
    for ruled_word in triggered:
        forbidden = set(rules.get(ruled_word, ()))
        if not forbidden:
            continue
        hits = forbidden & tag_words
        if len(hits) >= min_forbidden_hits:
            logger.debug(
                f"stock_filter: rejecting tags={sorted(tag_words)[:6]} for "
                f"query={query!r} — '{ruled_word}' hit {sorted(hits)}"
            )
            return True
    return False


__all__ = ["is_semantic_mismatch", "reset_cache", "DEFAULT_RULES"]
