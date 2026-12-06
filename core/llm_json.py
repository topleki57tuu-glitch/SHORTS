"""
Lenient JSON parsing helpers for LLM outputs.

LLMs frequently add markdown fences, leading prose, or a stray trailing
object even when prompted "return ONLY JSON". A single `json.loads()` call
then explodes with messages like `Extra data: line 1 column 201 (char 200)`,
forcing us into a fallback path that loses the AI-disclosure block, hashtag
injection, etc. This module centralises a tolerant parse:

    1. Strip code fences (```json ... ```).
    2. Try `json.loads` first (fast path for clean outputs).
    3. On JSONDecodeError, locate the first `{` (or `[`) and use
       `json.JSONDecoder.raw_decode` which parses the first well-formed
       value and discards anything after.

If you need a list at the top level, use `loads_lenient(raw, default=[])`
— the helper inspects the leading bracket.
"""
from __future__ import annotations

import json
import re
from typing import Any


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.MULTILINE)


def strip_fences(raw: str) -> str:
    """Remove leading/trailing markdown code fences."""
    if not raw:
        return raw
    return _FENCE_RE.sub("", raw.strip())


def loads_lenient(raw: str, default: Any = None) -> Any:
    """Parse `raw` as JSON, tolerating fences/preamble/trailing prose.

    Returns parsed object, or `default` if parsing is impossible.
    Raises only when `default` is the sentinel `_RAISE` (never the case
    by default — callers pass `default=None` and check the result).
    """
    if not raw or not raw.strip():
        return default
    text = strip_fences(raw)

    # Fast path.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Find the first '{' or '[' and feed the tail to raw_decode.
    brace = text.find("{")
    bracket = text.find("[")
    if brace < 0 and bracket < 0:
        return default
    if brace < 0:
        start = bracket
    elif bracket < 0:
        start = brace
    else:
        start = min(brace, bracket)

    try:
        obj, _end = json.JSONDecoder().raw_decode(text[start:])
        return obj
    except json.JSONDecodeError:
        return default
