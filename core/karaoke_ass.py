"""TikTok-style karaoke captions as an ASS subtitle file.

The legacy renderer (`VideoComposer._render_karaoke_window`) draws a fresh
RGBA frame in PIL for every active word and stitches them into moviepy.
That step is the single heaviest moviepy layer in the compose stage —
every output frame walks the karaoke clip and alpha-blends the active
window in pure Python.

This module emits the same word-by-word highlight as an ASS subtitle
file. ffmpeg's ``subtitles`` filter renders ASS with libass — written in
C, no per-frame Python — and can be chained directly into the prebake
filtergraph, eliminating the karaoke layer from moviepy entirely.

Visual fidelity vs PIL renderer
-------------------------------
- ✅ Same TikTok 3-word window, advancing word-by-word.
- ✅ Same active-word colours (yellow / orange-red / keyword palette
  via ``core.keyword_palette`` when available).
- ✅ Inactive words rendered white, active word highlighted.
- ✅ Bold Arial / Segoe UI, with a thick black outline.
- ✅ Semi-transparent dark box behind the whole line for readability.
- ⚠ Per-word "capsule" highlight (rounded background behind the active
  word) is approximated by ASS \\c colour change only — libass does
  not support per-character rounded fills. The active-word colour is
  preserved, so the cue still reads correctly.
- ⚠ The 8-px "lift" of the active word is dropped (libass has no
  per-glyph y-offset that would only apply to one word).

Off by default. Flip ``KARAOKE_VIA_ASS=True`` in ``.env`` to switch.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from core.logger import logger


WINDOW = 3
DEFAULT_FONT = "Arial"
# Keep in sync with VideoComposer.SUBTITLE_BOTTOM_OFFSET (px from bottom).
DEFAULT_BOTTOM_PX = 380
# Width / height defaults — match VideoComposer.WIDTH/HEIGHT (1080×1920).
DEFAULT_W = 1080
DEFAULT_H = 1920
# Font size is auto-shrunk by libass via wrap; 72 is the upstream base.
DEFAULT_FONT_SIZE = 72


_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"  # symbols & pictographs
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"  # misc symbols
    "\U0001F600-\U0001F64F"  # emoticons
    "\U0001F1E6-\U0001F1FF"  # regional flags
    "]+",
    flags=re.UNICODE,
)


def _strip_emoji(s: str) -> str:
    return _EMOJI_RE.sub("", s).strip()


def _ts(seconds: float) -> str:
    """Format seconds as ASS timestamp 'H:MM:SS.cc'."""
    s = max(0.0, float(seconds))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sec = s - h * 3600 - m * 60
    return f"{h}:{m:02d}:{sec:05.2f}"


def _rgb_to_ass(rgb: tuple[int, int, int]) -> str:
    """Convert an (R,G,B) tuple to ASS &HBBGGRR& notation."""
    r, g, b = (int(c) & 0xFF for c in rgb)
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def _escape(text: str) -> str:
    """Escape characters that have meaning in an ASS Dialogue Text field."""
    # ASS treats `{` `}` as override blocks and `\\N` as line break.
    return (
        text.replace("\\", "\\\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
    )


def _color_for(word: str, *, kw_lists) -> tuple[tuple[int, int, int], bool]:
    """Pick the active-word colour. Returns (rgb, is_emphasis_like).

    Falls back to the legacy yellow/orange split when the keyword palette
    module isn't available or fails. Mirrors the branching in
    ``VideoComposer._render_karaoke_window``.
    """
    if kw_lists is not None:
        try:
            from core.keyword_palette import color_for as _kw_color
            color, _cap = _kw_color(word, lists=kw_lists)
            if color is not None:
                # `color` is RGBA; drop alpha, keep channels.
                return (color[0], color[1], color[2]), False
        except Exception:
            pass
    # Legacy fallback — orange-red on emphasis (loosely: ALL CAPS / numbers
    # / punctuation-heavy), yellow otherwise. We re-implement the cheap
    # heuristic here to stay decoupled from VideoComposer state.
    stripped = re.sub(r"[^A-Za-zА-Яа-я0-9]", "", word)
    is_caps_or_num = bool(stripped) and (
        stripped.isupper() or any(ch.isdigit() for ch in stripped)
    )
    if is_caps_or_num:
        return (255, 80, 50), True
    return (255, 232, 0), False


def build_ass(
    words: list[dict],
    *,
    font: str = DEFAULT_FONT,
    font_size: int = DEFAULT_FONT_SIZE,
    width: int = DEFAULT_W,
    height: int = DEFAULT_H,
    bottom_px: int = DEFAULT_BOTTOM_PX,
) -> str:
    """Render the full ASS document text from word_timings.

    ``words`` items must expose ``word``, ``start``, ``end`` (seconds).
    Outputs a string ready to be written to disk (UTF-8).
    """
    if not words:
        return ""

    # Lazy keyword-palette load (matches the renderer behaviour).
    kw_lists = None
    try:
        from core.keyword_palette import _load as _kw_load
        kw_lists = _kw_load()
    except Exception as e:
        logger.debug(f"karaoke_ass: keyword_palette unavailable ({e})")

    # White for inactive, semi-transparent black for the line box.
    inactive_c = _rgb_to_ass((255, 255, 255))
    outline_c = _rgb_to_ass((0, 0, 0))
    # ASS BackColour is &HAABBGGRR& — alpha 0xAA, where 0x00 is opaque,
    # 0xFF is transparent. We want ~55% opacity behind the line, hence
    # alpha = 255 - int(0.55 * 255) ≈ 0x73, but the *Style* BackColour
    # uses inverted alpha just like other colour fields, so we encode
    # 0x55 (~33% transparent → ~67% opaque dark band).
    back_c = "&H8B000000&"

    # MarginV in ASS measures from the bottom of the screen (when
    # alignment is bottom-anchored, an=2/8). We want the karaoke band
    # ``bottom_px`` above the bottom edge.
    margin_v = max(0, int(bottom_px))

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {int(width)}\n"
        f"PlayResY: {int(height)}\n"
        "YCbCr Matrix: TV.709\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # BorderStyle=4 → opaque box; the box uses BackColour as fill.
        # Outline=4 sets the box padding; Shadow=0 — no drop shadow.
        f"Style: Default,{font},{int(font_size)},"
        f"{inactive_c},{inactive_c},{outline_c},{back_c},"
        "1,0,0,0,100,100,0,0,4,8,0,2,80,80,"
        f"{margin_v},1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
    )

    lines: list[str] = []
    n = len(words)
    for i, w in enumerate(words):
        start = float(w.get("start", 0.0) or 0.0)
        end = float(w.get("end", start + 0.4) or (start + 0.4))
        if end <= start:
            end = start + 0.05
        wstart = (i // WINDOW) * WINDOW
        window = [
            _strip_emoji(str((words[j].get("word") or "")))
            for j in range(wstart, min(n, wstart + WINDOW))
        ]
        active_idx = i - wstart
        active_word = window[active_idx] if active_idx < len(window) else ""
        active_rgb, _ = _color_for(active_word, kw_lists=kw_lists)
        active_c = _rgb_to_ass(active_rgb)

        # Compose the Text field: each word is separated by a single
        # space; the active word is wrapped in a colour-override block,
        # restored to white for the rest of the line.
        parts: list[str] = []
        for j, ww in enumerate(window):
            if not ww:
                continue
            esc = _escape(ww)
            if j == active_idx:
                # Kinetic scale-pop: accent words rendered larger via ASS
                # \fscx / \fscy overrides (static equivalent of the PIL
                # scale-pop in VideoComposer._render_karaoke_window).
                _ksc = ""
                try:
                    from core.kinetic_captions import classify_word as _kcw, SCALE_POP_TAGS, SCALE_POP_FACTOR
                    _kt = _kcw(active_word, kw_lists=kw_lists)
                    if _kt in SCALE_POP_TAGS:
                        _pct = int(SCALE_POP_FACTOR * 100)
                        _ksc = f"\\fscx{_pct}\\fscy{_pct}"
                except Exception:
                    pass
                parts.append(f"{{\\c{active_c}\\b1{_ksc}}}{esc}{{\\c{inactive_c}\\fscx100\\fscy100}}")
            else:
                parts.append(esc)
        text = " ".join(parts)
        if not text:
            continue

        lines.append(
            f"Dialogue: 0,{_ts(start)},{_ts(end)},Default,,0,0,0,,{text}"
        )

    return header + "\n".join(lines) + "\n"


def write_ass(
    words: list[dict],
    out_path: Path,
    **kwargs,
) -> Path | None:
    """Render and persist the ASS file. Returns the path on success."""
    try:
        text = build_ass(words, **kwargs)
        if not text:
            return None
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        return out_path
    except Exception as e:
        logger.warning(f"karaoke_ass: write failed ({e})")
        return None
