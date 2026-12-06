"""
On-screen citation overlay.

When `core.research.gather_for_topic` produced grounded fact bullets, we
also have the source list ([{title, url}, ...]). At render-time we want
to surface "Wikipedia · 2023" in the lower third for ~1.5s when the LLM
narrates a sentence that overlaps with the corresponding source.

Matching is heuristic and offline:
  1. For each source, derive 3-5 distinctive content tokens (proper nouns,
     numbers) from the fact text + source title.
  2. Walk through the word-timings; the FIRST window of N consecutive words
     containing ≥ 2 distinctive tokens is the source's anchor moment.
  3. Place the overlay starting at that timestamp.

This stays fail-open: missing word timings, missing sources, or a no-match
all return an empty overlay list.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


CITATION_DURATION_S = 1.5
MAX_CITATIONS_PER_VIDEO = 3
WINDOW_WORDS = 14            # sliding-window size when matching tokens
MIN_TOKEN_HITS = 2


# --------------- token extraction ---------------

_PROPER_RE = re.compile(r"[A-ZА-ЯЁ][\wа-яёA-Za-z]{2,}", re.UNICODE)
_NUM_RE = re.compile(r"\b\d{2,}\b")
_STOP = {
    "это", "так", "там", "очень", "сейчас", "также", "тогда", "сегодня",
    "вчера", "когда", "после", "если", "though", "however", "after", "when",
}


def _tokens_from_text(text: str, k: int = 5) -> list[str]:
    """Return up to k distinctive tokens from `text`, normalised to lower."""
    if not text:
        return []
    found = (_PROPER_RE.findall(text) or []) + (_NUM_RE.findall(text) or [])
    out: list[str] = []
    seen = set()
    for tok in found:
        norm = tok.lower()
        if norm in _STOP or norm in seen or len(norm) < 3:
            continue
        out.append(norm)
        seen.add(norm)
        if len(out) >= k:
            break
    return out


def _norm(word: str) -> str:
    return re.sub(r"[^\wа-яёa-z]+", "", (word or "").lower(), flags=re.UNICODE)


def find_anchor_for_source(
    tokens: list[str], words: list[dict], *, used_indices: set | None = None,
) -> int | None:
    """Return the word index where this source's anchor window starts, or None.

    Skips windows whose start index is already occupied by an earlier
    citation (`used_indices`) so two sources don't overlap.
    """
    if not tokens or not words:
        return None
    used = used_indices or set()
    norm_tokens = {t.lower() for t in tokens if t}
    if not norm_tokens:
        return None
    # Build normalized word list once.
    nw = [_norm(w.get("word", "")) for w in words]
    n = len(nw)
    for i in range(n):
        if i in used:
            continue
        end = min(n, i + WINDOW_WORDS)
        window = set(nw[i:end])
        hits = len(window & norm_tokens)
        if hits >= MIN_TOKEN_HITS:
            return i
    return None


# --------------- frame rendering ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_citation_frame(
    text: str, *, width: int, height: int,
) -> np.ndarray:
    """Upper-third pill with the source label.

    NOTE: moved from y=78% to y=12% to clear the karaoke subtitle band
    (subtitles sit at y ≈ height - SUBTITLE_BOTTOM_OFFSET ≈ 78% of H).
    The lower third was triple-stacking with subtitles + keyword cutaways.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = (text or "")[:48]
    font = _load_font(max(34, height // 38))
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x = 28
    pad_y = 14
    pill_w = tw + pad_x * 2
    pill_h = th + pad_y * 2
    x = (width - pill_w) // 2
    y = int(height * 0.12)  # upper third, clears subtitle band
    # Rounded-corner-ish pill via two rectangles + circles.
    draw.rounded_rectangle(
        (x, y, x + pill_w, y + pill_h),
        radius=pill_h // 2,
        fill=(0, 0, 0, 200),
        outline=(255, 255, 255, 230),
        width=2,
    )
    draw.text((x + pad_x, y + pad_y - 2), text, font=font,
              fill=(255, 255, 255, 255))
    return np.array(img)


# --------------- public API ---------------

def _truncate_words(text: str, limit: int) -> str:
    """Truncate ``text`` to at most ``limit`` chars on a word boundary,
    appending '…' if truncation happened. Avoids the "Как работает килл"
    style mid-word cut produced by a naive ``text[:limit]`` slice.
    """
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    # Reserve one char for the ellipsis.
    cut = text[: max(1, limit - 1)]
    # Walk back to the last whitespace so we don't slice through a word.
    sp = cut.rfind(" ")
    if sp >= max(8, limit // 2):
        cut = cut[:sp]
    return cut.rstrip(" ,.;:—-") + "…"


def label_for_source(src: dict) -> str:
    """Compact label like 'Wikipedia · ru.wikipedia.org' or 'Habr · 2024'."""
    title = (src.get("title") or "").strip()
    url = (src.get("url") or "").strip()
    host = ""
    if url:
        m = re.search(r"https?://([^/]+)", url)
        if m:
            host = m.group(1).lower()
            host = host[4:] if host.startswith("www.") else host
    if not host and title:
        return _truncate_words(title, 40)
    pretty_host = host
    if "wikipedia" in host:
        pretty_host = "Wikipedia"
    elif "habr" in host:
        pretty_host = "Habr"
    elif "ycombinator" in host or "news.yc" in host:
        pretty_host = "Hacker News"
    elif "3dnews" in host:
        pretty_host = "3DNews"
    if title:
        # If pretty_host is just the bare domain, prefer "title · domain"
        return f"{pretty_host} · {_truncate_words(title, 32)}"
    return pretty_host or "источник"


def build_overlays(
    *, ImageClip, width: int, height: int, duration_s: float,
    sources: list[dict] | None = None,
    facts: list[str] | None = None,
    words: list[dict] | None = None,
    fallback_first_seconds: float = 5.0,
):
    """Return a list of moviepy ImageClip overlays for citation pills.

    Strategy:
      1. For each source (capped at MAX_CITATIONS_PER_VIDEO), build tokens
         from its title + the matching fact bullet (if any), find the
         earliest non-overlapping anchor in `words`, place a pill at
         that timestamp.
      2. If a source can't be matched and `fallback_first_seconds > 0`,
         drop the FIRST unmatched source's pill at the head of the video
         (after the hook) so the audience at least sees one citation.
    """
    if not sources:
        return []
    if duration_s <= 0:
        return []
    sources = list(sources)[:MAX_CITATIONS_PER_VIDEO]
    facts = list(facts or [])
    words = list(words or [])

    used: set[int] = set()
    placements: list[tuple[float, str]] = []
    used_anchors_for_fallback = 0

    for i, src in enumerate(sources):
        seed_text = (src.get("title") or "")
        if i < len(facts):
            seed_text = f"{seed_text} {facts[i]}"
        tokens = _tokens_from_text(seed_text, k=5)
        anchor = find_anchor_for_source(tokens, words, used_indices=used)
        if anchor is None:
            if used_anchors_for_fallback == 0 and fallback_first_seconds > 0:
                placements.append((fallback_first_seconds, label_for_source(src)))
                used_anchors_for_fallback += 1
            continue
        used.add(anchor)
        try:
            t = float(words[anchor].get("start", 0.0))
        except Exception:
            continue
        if t >= duration_s - 0.5:
            continue
        placements.append((t, label_for_source(src)))

    if not placements:
        return []

    placements.sort(key=lambda p: p[0])
    clips = []
    for t, label in placements[:MAX_CITATIONS_PER_VIDEO]:
        d = min(CITATION_DURATION_S, max(0.5, duration_s - t - 0.2))
        frame = render_citation_frame(label, width=width, height=height)
        try:
            c = ImageClip(frame).set_start(t).set_duration(d)
            try:
                c = c.crossfadein(0.18).crossfadeout(0.25)
            except Exception:
                pass
            clips.append(c)
        except Exception as e:
            logger.debug(f"citation_overlay: clip build failed at t={t} ({e})")
    if clips:
        logger.info(
            f"citation_overlay: placed {len(clips)} citation(s): "
            + ", ".join(f"{t:.1f}s={l}" for t, l in placements[:len(clips)])
        )
    return clips
