"""
Animated big-claim text reveal.

When the script contains a "BIG CLAIM" sentence — short, declarative,
high-emphasis — render it as a typewriter-style character-by-character
reveal with a brief glitch on the active character. Lands on top of B-roll
in the upper third for ~1.5s.

Detection heuristics (no LLM call):
  - First sentence after a hook (always treat as a candidate).
  - Sentences with structural markers: "правда в том", "запомните", "вот
    что", "и ВДРУГ", "I'll tell you", "the truth is", "wait — ".
  - Sentences containing both ALL-CAPS word and a digit ("87% ВСЕХ ...").

Numpy-only frame builders for testing; moviepy clip wrapping behind a
caller-provided ImageClip factory.
"""
from __future__ import annotations

import random
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.logger import logger


REVEAL_DURATION_S = 1.5
HOLD_DURATION_S = 0.4   # how long the fully-typed line holds before fade
FRAMES_PER_REVEAL = 14  # reveal frames before the steady hold
GLITCH_PROBABILITY = 0.6  # chance that a frame's active char gets glitched
TEXT_COLOR = (255, 240, 90, 255)
STROKE_COLOR = (0, 0, 0, 255)
GLITCH_COLOR = (255, 60, 60, 255)
MAX_REVEALS_PER_VIDEO = 2

# Marker phrases that signal a "BIG CLAIM" sentence. Calibrated from
# audits of recent scripts where the detector silently produced zero
# reveals — original list missed the typical Russian explainer cues
# ("оказывается", "на самом деле", "именно поэтому"), turn-of-phrase
# reveals ("дело в том"), and superlative framings ("самый/единственный").
CLAIM_MARKERS = (
    # — original Russian set —
    r"правда\s+в\s+том",
    r"запомните",
    r"запомни",
    r"вот\s+что",
    r"и\s+вдруг",
    r"и\s+оказалось",
    # — expanded Russian reveal cues —
    r"оказывается",
    r"оказалось",
    r"на\s+самом\s+деле",
    r"именно\s+поэтому",
    r"дело\s+в\s+том",
    r"штука\s+в\s+том",
    r"секрет\s+в\s+том",
    r"никто\s+не\s+говорит",
    r"мало\s+кто\s+знает",
    r"главное",
    r"ключев(ой|ая|ое|ые)\s+момент",
    r"вот\s+в\s+чём\s+дело",
    r"знаеш(ь|и),?\s+почему",
    r"ответ\s+(вас\s+)?удиви",
    # — superlatives + uniqueness framings —
    r"единственн(ый|ая|ое|ые)",
    r"сам(ый|ая|ое|ые)\s+\w+",
    r"первы(й|е)\s+\w+",
    # — English —
    r"the\s+truth\s+is",
    r"i'll\s+tell\s+you",
    r"wait\s*—",
    r"believe\s+me",
    r"here'?s\s+the\s+thing",
    r"actually,?\s",
    r"turns\s+out",
    r"the\s+catch\s+is",
    r"nobody\s+(tells|talks)",
    r"the\s+real\s+reason",
    r"the\s+secret",
    r"the\s+only\s+\w+",
    r"the\s+(best|worst|biggest)",
)
_CLAIM_RE = re.compile("|".join(CLAIM_MARKERS), re.IGNORECASE | re.UNICODE)

# Standalone numeric-claim regex. Sentences carrying a hard
# percentage, year, or "N×" comparison are almost always the high-
# emphasis beat the viewer needs to remember — surface them as a
# reveal independent of whether they also contain an all-caps word.
_NUMERIC_CLAIM_RE = re.compile(
    r"\b("
    r"\d+\s*%|"                # 87%, 40 %
    r"\d+[.,]\d+\s*%|"         # 12.5%
    r"в\s+\d{3,4}\s+год|"      # в 2023 году
    r"\d+\s*раз[аео]?\s+(?:больше|меньше|быстрее|медленнее|дороже|дешевле)|"  # 5 раз быстрее
    r"\d+x|\d+×|"              # 10x, 10×
    r"\$\s?\d|"                # $200, $ 200
    r"\d+\s*(?:млн|млрд|тысяч|million|billion|thousand)\b"
    r")",
    re.IGNORECASE | re.UNICODE,
)


# --------------- detection ---------------

def find_claim_seconds(
    script: str, words: list[dict], *, max_reveals: int = MAX_REVEALS_PER_VIDEO,
) -> list[tuple[float, str]]:
    """Return a list of (start_s, claim_text) tuples ordered by appearance."""
    if not script or not words:
        return []
    sentences = [
        s.strip() for s in re.split(r"(?<=[.!?])\s+", script.strip())
        if s.strip()
    ]
    if not sentences:
        return []
    # Build word position index: list of (token_norm, t_start)
    norm_words = []
    for w in words:
        token = (w.get("word") or "").strip()
        if not token:
            continue
        nw = re.sub(r"[^\w%$]+", "", token.lower(), flags=re.UNICODE)
        try:
            t = float(w.get("start", 0.0))
        except Exception:
            t = 0.0
        norm_words.append((nw, t))

    out: list[tuple[float, str]] = []
    cursor = 0
    for sent in sentences:
        if len(out) >= max_reveals:
            break
        bare = sent[:140]
        # Decide if sentence is a "claim".
        is_claim = bool(_CLAIM_RE.search(bare))
        if not is_claim:
            # Numeric-claim heuristic — a hard percentage / year / Nx
            # comparison is a stand-alone reveal trigger. Used to
            # require all-caps in the SAME sentence, which excluded
            # most natural-cadence scripts where the LLM doesn't
            # caps-lock anything (audit of video_67 showed zero
            # reveals despite "в 2023 году исследования показали").
            if _NUMERIC_CLAIM_RE.search(bare):
                is_claim = True
        if not is_claim:
            # Legacy fallback: ALL-CAPS word alongside any digit.
            # Caught the old style where the LLM SHOUTED an emphasis
            # word — keep it so we don't regress on those scripts.
            has_caps = any(
                len(w) >= 3 and w.isalpha() and w.upper() == w
                for w in re.findall(r"[\wа-яё]+", bare, flags=re.UNICODE)
            )
            has_num = bool(re.search(r"\d", bare))
            if has_caps and has_num:
                is_claim = True
        if not is_claim:
            continue
        # Find anchor word for this sentence — first non-trivial token.
        first_tok = None
        for tok in re.findall(r"[\wа-яё]+", bare.lower(), flags=re.UNICODE):
            if len(tok) >= 3:
                first_tok = tok
                break
        if not first_tok:
            continue
        # Search from `cursor` onward.
        anchor_t = None
        for j in range(cursor, len(norm_words)):
            if first_tok in norm_words[j][0] or norm_words[j][0] in first_tok:
                anchor_t = norm_words[j][1]
                cursor = j + 1
                break
        if anchor_t is None:
            continue
        out.append((round(anchor_t, 2), bare))
    return out


# --------------- frame rendering ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_lines(text: str, font: ImageFont.ImageFont, max_w: int) -> list[str]:
    """Greedy word-wrap by visual width. Falls back to char-wrap for the
    rare token wider than ``max_w`` (e.g. a long URL with no spaces).
    """
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    words = (text or "").split(" ")
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip() if cur else w
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_w:
            cur = trial
            continue
        # Word doesn't fit alongside cur — flush cur, start new line.
        if cur:
            lines.append(cur)
        # If the word itself is wider than max_w, char-wrap it.
        bbox = draw.textbbox((0, 0), w, font=font)
        if (bbox[2] - bbox[0]) > max_w:
            chunk = ""
            for ch in w:
                trial2 = chunk + ch
                bb = draw.textbbox((0, 0), trial2, font=font)
                if (bb[2] - bb[0]) > max_w and chunk:
                    lines.append(chunk)
                    chunk = ch
                else:
                    chunk = trial2
            cur = chunk
        else:
            cur = w
    if cur:
        lines.append(cur)
    return lines


def render_reveal_frame(
    full_text: str, *, n_chars: int, width: int, height: int,
    glitch_active: bool = False, seed: int = 0,
    max_lines: int = 3,
) -> np.ndarray:
    """Render the typewriter frame showing only the first n_chars chars.

    Long claims wrap across up to ``max_lines`` lines and shrink to fit;
    typing progresses left→right, top→bottom respecting that wrap so the
    layout doesn't jump as new characters appear.
    """
    rng = random.Random(seed)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = (full_text or "")[:140]
    n_chars = max(0, min(len(text), int(n_chars)))
    if n_chars == 0:
        return np.array(img)

    # Shrink-to-fit: pick the largest size where the FULL wrapped text
    # fits in (max_w × max_h). max_h budgets the upper third for the
    # reveal so it never collides with the karaoke band at y ≈ 0.78.
    max_w = width - 80
    max_h = int(height * 0.36)  # claim lives in upper ~third
    size = max(48, height // 13)
    font = _load_font(size)
    lines = _wrap_lines(text, font, max_w)
    while size >= 28:
        font = _load_font(size)
        lines = _wrap_lines(text, font, max_w)
        line_h = size + 14
        # Keep within budget AND within the line cap so the claim still
        # reads as a beat (more than 3 lines looks like a paragraph).
        if len(lines) <= max_lines and line_h * len(lines) <= max_h:
            break
        size -= 4
    # If we hit the floor still over the cap, force-truncate the lines.
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        # Append "…" to the last visible line so the truncation is
        # visible rather than feeling like a render bug.
        last = lines[-1].rstrip()
        if not last.endswith("…"):
            lines[-1] = last + "…"
    line_h = size + 14
    total_h = line_h * len(lines)

    # Map a char offset in the unwrapped string to a (line_idx, char_in_line).
    # We added 1 char per line break (the space we ate when wrapping).
    char_cursors: list[int] = []
    acc = 0
    for ln in lines:
        char_cursors.append(acc)
        acc += len(ln) + 1  # +1 for the inter-word space we consumed
    # Total visual cursor for caret/glitch position.
    last_line_idx = 0
    last_visible_count = 0

    y0 = int(height * 0.16)
    for li, line in enumerate(lines):
        cstart = char_cursors[li]
        cend = cstart + len(line)
        if n_chars <= cstart:
            break  # not yet revealed
        # Number of chars of THIS line that are revealed.
        vc = min(len(line), n_chars - cstart)
        if vc <= 0:
            continue
        visible = line[:vc]
        # If we're glitching, only the CURRENT (last) visible char on
        # the last revealed line gets glitched.
        is_current_line = (n_chars > cstart and n_chars <= cend)
        do_glitch = bool(glitch_active and is_current_line and vc > 0
                         and n_chars < len(text))
        rendered = visible
        if do_glitch:
            rendered = visible[:-1] + rng.choice("@#%&!?$/\\")
        bbox = draw.textbbox((0, 0), rendered, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        x = (width - tw) // 2
        y = y0 + li * line_h
        # Stroke.
        for dx in range(-4, 5, 2):
            for dy in range(-4, 5, 2):
                if dx or dy:
                    draw.text((x + dx, y + dy), rendered, font=font, fill=STROKE_COLOR)
        # Body (split into head + glitched tail for two-tone fill).
        if do_glitch and len(rendered) > 0:
            head = rendered[:-1]
            tail = rendered[-1]
            draw.text((x, y), head, font=font, fill=TEXT_COLOR)
            head_bb = draw.textbbox((0, 0), head, font=font)
            head_w = head_bb[2] - head_bb[0]
            draw.text((x + head_w, y), tail, font=font, fill=GLITCH_COLOR)
        else:
            draw.text((x, y), rendered, font=font, fill=TEXT_COLOR)
        # Track where the caret should sit if we're mid-reveal.
        if is_current_line:
            last_line_idx = li
            last_visible_count = vc
            # Position of caret = end of THIS line's rendered text.
            caret_x = x + tw + 6
            caret_y = y
            caret_h = th
            caret_w = max(4, size // 12)

    # Caret cursor at the end of the last revealed character (only
    # while still typing; once fully revealed, no caret).
    if n_chars > 0 and n_chars < len(text):
        try:
            draw.rectangle(
                (caret_x, caret_y, caret_x + caret_w, caret_y + caret_h),
                fill=TEXT_COLOR,
            )
        except NameError:
            pass

    # Silence "unused variable" lint without actually changing behaviour.
    _ = (total_h, last_line_idx, last_visible_count)
    return np.array(img)


# --------------- public API ---------------

def build_overlays(
    *, ImageClip, width: int, height: int, duration_s: float,
    script: str, words: list[dict] | None,
):
    """Return moviepy ImageClips for each detected claim's reveal."""
    if duration_s <= 0:
        return []
    placements = find_claim_seconds(script or "", words or [])
    if not placements:
        return []
    out = []
    for t_start, text in placements:
        if t_start >= duration_s - 0.5:
            continue
        # Reveal phase frames.
        reveal_frames = max(4, FRAMES_PER_REVEAL)
        reveal_dur = min(REVEAL_DURATION_S, max(0.4, duration_s - t_start - 0.3))
        per_dur = reveal_dur / reveal_frames
        char_steps = max(1, len(text) // reveal_frames)
        cur_t = t_start
        for i in range(reveal_frames):
            n_chars = min(len(text), (i + 1) * char_steps)
            seed = int(t_start * 1000) + i
            glitch_now = (i < reveal_frames - 1) and (random.Random(seed).random() < GLITCH_PROBABILITY)
            try:
                frame = render_reveal_frame(
                    text, n_chars=n_chars, width=width, height=height,
                    glitch_active=glitch_now, seed=seed,
                )
                clip = ImageClip(frame).set_start(cur_t).set_duration(per_dur)
                out.append(clip)
            except Exception as e:
                logger.debug(f"text_reveal: clip build failed ({e})")
                break
            cur_t += per_dur
        # Hold phase: full text static for HOLD_DURATION_S.
        try:
            hold_dur = min(HOLD_DURATION_S, max(0.0, duration_s - cur_t - 0.05))
            if hold_dur > 0:
                final = render_reveal_frame(
                    text, n_chars=len(text), width=width, height=height,
                )
                clip = ImageClip(final).set_start(cur_t).set_duration(hold_dur)
                try:
                    clip = clip.crossfadeout(min(0.25, hold_dur * 0.6))
                except Exception:
                    pass
                out.append(clip)
        except Exception as e:
            logger.debug(f"text_reveal: hold build failed ({e})")
    if out:
        logger.info(
            f"text_reveal: placed {len(placements)} reveal(s): "
            + ", ".join(f"{t:.1f}s='{tx[:30]}'" for t, tx in placements)
        )
    return out
