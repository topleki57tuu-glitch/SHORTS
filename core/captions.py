"""
SRT caption generation from word-level timings.

YouTube indexes uploaded captions for SEO and auto-translates them into all
supported languages — a free reach multiplier. We already have word-level
timestamps from faster-whisper, so generating accurate SRT is essentially
free at render-time.

Pipeline integration:
  - `write_srt_for_video(video_id, words, lang="ru")` — called in
    `generate_full` right after `transcribe_words` succeeds.
  - `youtube_publisher.upload_captions()` — called from the publish task once
    we have the external video id.

Format reference: https://en.wikipedia.org/wiki/SubRip
"""
from __future__ import annotations

from pathlib import Path

from config import settings
from core.logger import logger


def _ts(seconds: float) -> str:
    """Format seconds as SRT timestamp HH:MM:SS,mmm."""
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def words_to_srt(
    words: list,
    *,
    max_chars: int = 42,
    max_dur: float = 3.5,
    min_gap_split: float = 0.6,
) -> str:
    """Group `words` (list of {word, start, end}) into readable SRT phrases.

    Splits on: char count, total duration, or a long gap between words.
    """
    if not words:
        return ""

    phrases: list[dict] = []
    cur_words: list[str] = []
    cur_start: float | None = None
    cur_end: float = 0.0
    prev_end: float | None = None

    for w in words:
        try:
            text = str(w.get("word") or w.get("text") or "").strip()
            start = float(w.get("start", 0.0) or 0.0)
            end = float(w.get("end", start) or start)
        except Exception:
            continue
        if not text:
            continue

        # Decide whether to flush the current phrase BEFORE adding this word.
        candidate_len = sum(len(x) + 1 for x in cur_words) + len(text)
        long_gap = prev_end is not None and (start - prev_end) >= min_gap_split
        too_long = candidate_len > max_chars
        too_old = cur_start is not None and (end - cur_start) > max_dur

        if cur_words and (too_long or long_gap or too_old):
            phrases.append({
                "start": cur_start or 0.0,
                "end": max(cur_end, (cur_start or 0.0) + 0.4),
                "text": " ".join(cur_words),
            })
            cur_words = []
            cur_start = None

        if cur_start is None:
            cur_start = start
        cur_words.append(text)
        cur_end = end
        prev_end = end

    if cur_words and cur_start is not None:
        phrases.append({
            "start": cur_start,
            "end": max(cur_end, cur_start + 0.4),
            "text": " ".join(cur_words),
        })

    # Render SRT.
    lines: list[str] = []
    for i, p in enumerate(phrases, 1):
        lines.append(str(i))
        lines.append(f"{_ts(p['start'])} --> {_ts(p['end'])}")
        lines.append(p["text"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def srt_path_for(video_id: int) -> Path:
    p = settings.PROJECT_ROOT / "output" / "audio"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"video_{video_id}.srt"


def write_srt_for_video(video_id: int, words: list, *, lang: str = "ru") -> str | None:
    """Generate and persist an SRT file. Returns path or None on failure."""
    try:
        if not words:
            return None
        srt = words_to_srt(words)
        if not srt.strip():
            return None
        out = srt_path_for(video_id)
        out.write_text(srt, encoding="utf-8")
        logger.info(f"captions: wrote {out} ({len(words)} words, lang={lang})")
        return str(out)
    except Exception as e:
        logger.warning(f"captions: write_srt failed for video {video_id}: {e}")
        return None
