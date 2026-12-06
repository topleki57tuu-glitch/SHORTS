"""
Inject SSML ``<break time="..."/>`` tags into ElevenLabs prompt text to add
micro-pauses where a human narrator would naturally breathe — before
reveal phrases, after rhetorical questions, around numbers/percentages.

ElevenLabs supports a subset of SSML in ``eleven_multilingual_v2`` and
peers; ``<break time="500ms"/>`` is processed and removed from the
spoken output (and, in our experience, from the character alignment
response too — but ``_group_chars_to_words`` guards against that
defensively, so a SDK regression won't break karaoke).

This is a heuristic injector — no LLM call, no token cost. Safe to apply
unconditionally, but gated behind ``ELEVENLABS_SSML_BREAKS_ENABLED`` so
operators can roll back instantly if a future EL change degrades quality.
"""
from __future__ import annotations

import re

# Phrases that typically introduce a "reveal" — viewers retain better
# when the narrator pauses just before. Keep cheap stem-prefix matches
# so morphological variants (решение / решения / решений) all hit.
_REVEAL_RU = (
    "решение", "решени",      # solution / solutions
    "ответ",                   # the answer
    "трюк",                    # trick
    "лайфхак",
    "секрет",
    "хак",
    "правильно",
    "вот так",
    "нужно использовать",
    "используй",
    "используйте",
)
_REVEAL_EN = (
    "the solution",
    "the answer",
    "the trick",
    "instead",
    "you should",
    "use ",
    "actually",
    "the secret",
)

# Pause durations (ms). Tuned to feel natural at 1.0x speed; ``AUDIO_SPEED``
# > 1 effectively scales them down on playback, which is fine — pauses
# survive shrinking better than speech does.
PAUSE_BEFORE_REVEAL_MS = 350
PAUSE_AFTER_QUESTION_MS = 250
PAUSE_AROUND_NUMBER_MS = 150


_NUMBER_RE = re.compile(r"(?<![A-Za-zА-Яа-я0-9])(\d{1,4}(?:[.,]\d+)?%?)(?![A-Za-zА-Яа-я])")
_QUESTION_END_RE = re.compile(r"\?\s+(?=[A-ZА-ЯЁ])")  # only when next sentence starts


def _make_break(ms: int) -> str:
    return f'<break time="{int(max(50, min(2000, ms)))}ms"/>'


def inject_breaks(text: str, *, lang: str = "ru") -> str:
    """Return ``text`` with SSML ``<break>`` tags inserted at retention points.

    Idempotent on already-tagged text — we never add a break adjacent to
    one that already exists, so re-running this on its own output is a
    no-op modulo whitespace.
    """
    if not text or not text.strip():
        return text
    if "<break" in text:
        # Caller already injected breaks — respect their choices.
        return text

    out = text

    # 1. Pause AFTER a question mark when a new sentence follows.
    out = _QUESTION_END_RE.sub(
        lambda m: m.group(0).rstrip() + " " + _make_break(PAUSE_AFTER_QUESTION_MS) + " ",
        out,
    )

    # 2. Pause around standalone numbers (3 hours, 70%, 2025) — short
    # enough to feel like emphasis, not stutter.
    def _num_sub(m: re.Match) -> str:
        return f"{_make_break(PAUSE_AROUND_NUMBER_MS)} {m.group(1)} "
    out = _NUMBER_RE.sub(_num_sub, out)

    # 3. Pause BEFORE reveal phrases. We look for the phrase mid-sentence
    # and inject before the matching word; only one break per phrase
    # occurrence so we don't overload short scripts.
    reveal = _REVEAL_RU if lang.startswith("ru") else _REVEAL_EN
    for stem in reveal:
        # \b doesn't play with Cyrillic; use lookarounds for word boundary.
        pat = re.compile(rf"(?<![A-Za-zА-Яа-я0-9])({re.escape(stem)})", re.IGNORECASE)
        out = pat.sub(
            lambda m: f"{_make_break(PAUSE_BEFORE_REVEAL_MS)} {m.group(1)}",
            out,
            count=2,  # cap at 2 per stem to avoid SSML-spam in repetitive scripts
        )

    # Squash runs of whitespace introduced by substitutions.
    out = re.sub(r"\s+", " ", out).strip()
    return out


_SSML_TAG_RE = re.compile(r"<[^>]+>")


def strip_ssml(text: str) -> str:
    """Remove every SSML tag (``<break .../>``, etc.) from a string.

    Used by sidecar/word-alignment paths that need the *spoken* text
    without markup, so karaoke captions don't display ``<break``.
    """
    if not text:
        return text
    return _SSML_TAG_RE.sub("", text)
