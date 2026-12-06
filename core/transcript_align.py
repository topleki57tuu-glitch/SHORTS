"""
Whisper transcript → script ground-truth aligner.

Whisper occasionally mishears TTS-generated speech and emits phonetic
near-misses — e.g. ``ОБЛИЧНЫЕ`` for ``ОБЛАЧНЫЕ``, ``СЛЕДАЛАНИЕ`` for
``ИССЛЕДОВАНИЕ``, ``ПОКАЗАТЕЛЕТ`` for ``ПОКАЗАЛИ``. These artefacts
land verbatim in karaoke / SRT / overlays and look like typos to the
viewer. We have the *exact* script the TTS read — so we can snap each
Whisper word to its nearest script counterpart whenever the two are
close enough to be plausibly the same word.

Algorithm:
  1. Tokenise the script into "core" words (strip punctuation, drop empty).
  2. Walk the Whisper word list left-to-right, maintaining a movable
     anchor into the script tokens.
  3. For each Whisper word, look at a small window around the anchor
     (±SEARCH_WINDOW tokens). Compute Levenshtein-based similarity
     against every candidate.
  4. If the BEST candidate scores above ``MIN_SIMILARITY`` and is
     strictly better than the literal Whisper word, replace.
     Re-anchor on the matched script index so we don't desync.
  5. Tokens already consumed (e.g. matched + advanced past) aren't
     re-used.

Designed to be soft-failing: any unexpected input shape returns the
original list unmodified, never raising.
"""
from __future__ import annotations

import re
from typing import Iterable

from core.logger import logger


# Window of script tokens searched around the current anchor when looking
# for a match for a Whisper word. ±4 is generous enough to absorb
# Whisper's occasional skip/insert, tight enough to stop us snapping a
# rare word to a topically-irrelevant duplicate elsewhere in the script.
SEARCH_WINDOW = 4

# Required similarity for a swap. Calibrated so:
#   ``ОБЛИЧНЫЕ`` vs ``ОБЛАЧНЫЕ``  → 0.875 ✅
#   ``СЛЕДАЛАНИЕ`` vs ``ИССЛЕДОВАНИЕ`` → 0.667 ✅
#   ``ПОКАЗАТЕЛЕТ`` vs ``ПОКАЗАЛИ``    → 0.636 ✅
# But:
#   ``КОТ`` vs ``ПЁС`` → 0.0 ❌ (won't snap unrelated words)
MIN_SIMILARITY = 0.62


_PUNCT_RX = re.compile(r"[^\w\-]+", re.UNICODE)


def _normalize(word: str) -> str:
    """Lower-case, strip surrounding punctuation. Hyphens kept (compound
    words like ``ИИ-моделей`` should match a script token with the same
    hyphen)."""
    if not word:
        return ""
    return _PUNCT_RX.sub("", word).lower()


def _levenshtein(a: str, b: str) -> int:
    """Iterative Levenshtein edit distance. Returns the minimum number
    of single-character insertions / deletions / substitutions.

    Linear-space DP (only the previous row is retained). For our
    purposes both inputs are short (<30 chars) so the asymptotic win
    isn't important, but keeping the helper allocation-light pays off
    when called O(words×window) times per video.
    """
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(
                curr[-1] + 1,        # insertion
                prev[j] + 1,         # deletion
                prev[j - 1] + cost,  # substitution
            ))
        prev = curr
    return prev[-1]


def _similarity(a: str, b: str) -> float:
    """1 − edit_distance / max(len). Range [0, 1]; 1 == identical."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    longest = max(len(a), len(b))
    return 1.0 - _levenshtein(a, b) / longest


def _tokenize_script(script: str) -> list[str]:
    """Split a script into word-level tokens. Punctuation is dropped at
    the boundary but kept inside the token if it's a hyphen / digit /
    word character. Returns a list of original-case tokens (so we
    preserve capitalisation downstream when we substitute back)."""
    if not script:
        return []
    # Split on whitespace first, then strip leading/trailing punctuation
    # while keeping the *interior* intact (so ``20%`` stays ``20%`` and
    # ``ИИ-модель,`` becomes ``ИИ-модель``).
    raw = script.split()
    out: list[str] = []
    for w in raw:
        cleaned = w.strip(" \t\r\n\"'`«»()[]{}.,!?:;…—–-")
        if cleaned:
            out.append(cleaned)
    return out


def align_words(
    words: list[dict] | None,
    script: str,
    *,
    min_similarity: float = MIN_SIMILARITY,
    search_window: int = SEARCH_WINDOW,
) -> list[dict]:
    """Snap each Whisper-transcribed word to its closest script token.

    Returns a new list of dicts with the same ``start``/``end`` floats
    but a corrected ``word``. The original list is never mutated.

    Soft-fails: malformed inputs or empty script return ``words``
    unchanged (or an empty list if ``words`` itself was None).
    """
    if not words:
        return words or []
    if not script or not script.strip():
        return list(words)

    script_tokens = _tokenize_script(script)
    if not script_tokens:
        return list(words)

    # Lower-cased forms used purely for the similarity test — we still
    # substitute back the ORIGINAL-case token so casing stays correct.
    script_lc = [_normalize(t) for t in script_tokens]

    out: list[dict] = []
    anchor = 0  # next script index we *expect* to match against
    replacements = 0

    for w in words:
        try:
            raw = (w.get("word") or "").strip()
        except AttributeError:
            # Whisper word was not a dict — pass through untouched.
            out.append(w)
            continue
        if not raw:
            out.append(dict(w))
            continue
        norm = _normalize(raw)
        if not norm:
            out.append(dict(w))
            continue

        # Window: [anchor - search_window, anchor + search_window]
        # clamped to script bounds. Looking BACKWARDS as well as
        # forwards covers Whisper splitting a script word into two
        # (e.g. ``интер-фейс`` heard as ``интер`` + ``фейс``) — both
        # halves would want to re-anchor on the same script token.
        lo = max(0, anchor - search_window)
        hi = min(len(script_tokens), anchor + search_window + 1)

        best_idx = -1
        best_sim = 0.0
        for i in range(lo, hi):
            cand = script_lc[i]
            if not cand:
                continue
            sim = _similarity(norm, cand)
            if sim > best_sim:
                best_sim = sim
                best_idx = i
            # Perfect match: stop early.
            if sim == 1.0:
                break

        new_word = dict(w)
        if best_idx >= 0 and best_sim >= min_similarity:
            replacement = script_tokens[best_idx]
            # Preserve any trailing punctuation Whisper attached so SRT
            # / karaoke renderers don't lose sentence boundaries. We
            # detect this by comparing raw vs the punctuation-stripped
            # norm — the difference is the trailing/leading punctuation.
            lead = ""
            trail = ""
            head_strip = raw.lstrip(" \t\"'`«»([{")
            if head_strip != raw:
                lead = raw[:len(raw) - len(head_strip)]
            tail_strip = head_strip.rstrip(" \t\"'`»)]}.,!?:;…—–-")
            if tail_strip != head_strip:
                trail = head_strip[len(tail_strip):]
            new_word["word"] = f"{lead}{replacement}{trail}"
            if new_word["word"] != raw:
                replacements += 1
            # Advance anchor PAST the matched script token. Whisper words
            # generally arrive in script order, so once we've claimed a
            # token we move on.
            anchor = best_idx + 1
        else:
            # No confident match — keep Whisper's output verbatim. Don't
            # advance the anchor (the next Whisper word might still line
            # up against an earlier script token we skipped over because
            # Whisper dropped a word entirely).
            pass
        out.append(new_word)

    if replacements:
        logger.info(
            f"transcript_align: snapped {replacements}/{len(words)} Whisper "
            f"words to script (min_similarity={min_similarity})"
        )
    return out
