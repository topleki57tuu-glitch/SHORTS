"""
Align background scenes to narrative beats.

A "beat" is a structural section of the script (HOOK / CONTEXT / BEAT1 / TWIST / BEAT2 / LOOP),
separated in the LLM output by blank lines. We map each beat to a time range using
word-level timestamps from faster-whisper. Falls back gracefully when:
  - The script has no blank-line structure -> split by sentences into N parts.
  - Words are missing -> equal time slicing.
"""

import re
from core.logger import logger


def split_beats(script: str, target_n: int = 6) -> list:
    """Return list of beat strings. Prefers blank-line split; falls back to sentence groups."""
    if not script:
        return []
    text = re.sub(r"\[[^\]]+\]", " ", script)
    text = re.sub(r"\*+", "", text)
    # 1) Prefer blank-line separated beats (per upgraded prompt).
    beats = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(beats) >= 3:
        return beats
    # 2) Fallback: split by sentences and group into target_n buckets.
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    if not sentences:
        return [text.strip()]
    if len(sentences) <= target_n:
        return sentences
    # group sentences evenly into target_n buckets
    out, per = [], len(sentences) / target_n
    for i in range(target_n):
        a = int(round(i * per))
        b = int(round((i + 1) * per))
        chunk = " ".join(sentences[a:b]).strip()
        if chunk:
            out.append(chunk)
    return out or sentences


def _norm(w: str) -> str:
    return re.sub(r"[^\w]+", "", w, flags=re.UNICODE).lower()


def align_beats(beats: list, words: list, audio_duration: float) -> list:
    """Return list of (start, end) seconds, one per beat.

    Strategy: walk the words list once; for each beat take its first token,
    advance the word cursor until we find it; that becomes the beat start.
    End = next beat's start (or audio_duration for the last).
    Falls back to equal slicing if anything looks off.
    """
    if not beats:
        return []
    n = len(beats)
    if not words:
        slot = audio_duration / n
        return [(i * slot, (i + 1) * slot) for i in range(n)]

    flat = [(_norm(w.get("word", "")), float(w.get("start", 0.0))) for w in words]
    flat = [(t, s) for t, s in flat if t]
    if not flat:
        slot = audio_duration / n
        return [(i * slot, (i + 1) * slot) for i in range(n)]

    starts = []
    cursor = 0
    for beat in beats:
        first_tokens = [_norm(t) for t in beat.split()[:3] if _norm(t)]
        if not first_tokens:
            starts.append(flat[cursor][1] if cursor < len(flat) else audio_duration)
            continue
        head = first_tokens[0]
        found = None
        for j in range(cursor, len(flat)):
            if flat[j][0] == head or flat[j][0].startswith(head[:5]):
                found = j
                break
        if found is None:
            # accept whatever the cursor points to
            found = cursor
        starts.append(flat[found][1])
        cursor = max(cursor, found + 1)

    # enforce monotonic + within bounds
    starts = [max(0.0, min(audio_duration, s)) for s in starts]
    for i in range(1, len(starts)):
        if starts[i] <= starts[i - 1]:
            starts[i] = min(audio_duration, starts[i - 1] + 0.5)

    ranges = []
    for i in range(n):
        s = starts[i]
        e = starts[i + 1] if i + 1 < n else audio_duration
        if e - s < 1.0:
            e = min(audio_duration, s + 1.0)
        ranges.append((s, e))

    # Final sanity: if total deviates wildly, fall back to equal split.
    total = sum(e - s for s, e in ranges)
    if total < audio_duration * 0.6 or total > audio_duration * 1.4:
        logger.warning(f"Scene align: aligned total={total:.1f}s vs audio={audio_duration:.1f}s; equal split")
        slot = audio_duration / n
        ranges = [(i * slot, (i + 1) * slot) for i in range(n)]
    return ranges
