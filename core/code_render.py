"""
Carbon-style code-card renderer.

Produces a 1080×N PNG that resembles a macOS terminal window with three
traffic-light dots, a dark gradient background, and syntax-highlighted
code drawn with a monospace font (JetBrains Mono / Fira Code / Consolas
fallback chain).

Used by ``video_composer`` to overlay the card on top of B-roll while
the narrator says the matching line — vastly more useful than abstract
stock footage for an IT-tutorial Short.

The renderer is pure-PIL: no external services (no Carbon API), no
Chrome/Puppeteer. That keeps it cheap, deterministic, and offline-safe.
Tokenisation is done by Pygments, which already ships with this project.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pygments import lex
from pygments.lexers import get_lexer_by_name
from pygments.token import Token
from pygments.util import ClassNotFound

from core.logger import logger


# ---- visual constants ----

WIDTH = 1000               # final card width in px (fits 1080 frame with margin)
PADDING_X = 48             # horizontal text padding inside the window
PADDING_TOP = 88           # leaves room for the title bar / traffic lights
PADDING_BOTTOM = 48
LINE_SPACING_PX = 12
FONT_SIZE = 36
RADIUS = 28                # rounded-corner radius
SHADOW_BLUR = 18
TITLE_BAR_HEIGHT = 56

# Dracula-ish palette: warm, high-contrast, reads well at 1080p.
PALETTE = {
    "bg_top":      (40, 42, 54),       # window body top
    "bg_bottom":   (28, 30, 40),       # window body bottom
    "title_bar":   (50, 52, 64),
    "dot_red":     (255, 95,  86),
    "dot_yellow":  (255, 189, 46),
    "dot_green":   (39,  201, 63),
    "shadow":      (0,    0,  0, 140),

    # Token colours
    "text":        (248, 248, 242),
    "comment":     (98,  114, 164),
    "keyword":     (255, 121, 198),    # pink
    "string":      (241, 250, 140),    # yellow
    "number":      (189, 147, 249),    # purple
    "name_func":   (80,  250, 123),    # green
    "name_class":  (139, 233, 253),    # cyan
    "name_builtin":(139, 233, 253),
    "operator":    (255, 121, 198),
    "punct":       (248, 248, 242),
}


# ---- font discovery (Windows-friendly) ----

_FONT_CANDIDATES = [
    "JetBrainsMono-Regular.ttf",
    "FiraCode-Regular.ttf",
    "consola.ttf",     # Windows Consolas
    "DejaVuSansMono.ttf",
    "Courier New.ttf",
    "cour.ttf",
]


def _load_font(size: int) -> ImageFont.ImageFont:
    """Resolve the best available monospace font, with a graceful fallback.

    PIL's ``truetype`` accepts a family name on Windows; we still try
    file-name candidates first so the chosen font is deterministic across
    machines that have multiple monospace fonts installed.
    """
    for cand in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(cand, size)
        except (OSError, IOError):
            continue
    # PIL's bundled fallback — bitmap, ugly, but never crashes.
    logger.warning("code_render: no truetype monospace found; using PIL default")
    return ImageFont.load_default()


# ---- pygments token → palette colour ----

def _token_color(token_type) -> tuple[int, int, int]:
    """Map a Pygments token to a palette RGB."""
    t = token_type
    while t is not None:
        if t in Token.Comment:
            return PALETTE["comment"]
        if t in Token.Keyword:
            return PALETTE["keyword"]
        if t in Token.String:
            return PALETTE["string"]
        if t in Token.Number:
            return PALETTE["number"]
        if t in Token.Name.Function:
            return PALETTE["name_func"]
        if t in Token.Name.Class:
            return PALETTE["name_class"]
        if t in Token.Name.Builtin or t in Token.Name.Builtin.Pseudo:
            return PALETTE["name_builtin"]
        if t in Token.Operator:
            return PALETTE["operator"]
        if t in Token.Punctuation:
            return PALETTE["punct"]
        t = t.parent
    return PALETTE["text"]


# ---- main render ----

def _measure_height(lines: list[str], font: ImageFont.ImageFont) -> int:
    """Total pixel height needed for N rendered lines plus inter-line spacing."""
    if not lines:
        return 0
    bbox = font.getbbox("Ag")  # representative ascender + descender
    line_h = (bbox[3] - bbox[1])
    return line_h * len(lines) + LINE_SPACING_PX * max(0, len(lines) - 1)


def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int],
                       bottom: tuple[int, int, int]) -> Image.Image:
    """Return an RGB image with a top→bottom linear gradient."""
    w, h = size
    grad = Image.new("RGB", size, top)
    px = grad.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top[0] * (1 - t) + bottom[0] * t)
        g = int(top[1] * (1 - t) + bottom[1] * t)
        b = int(top[2] * (1 - t) + bottom[2] * t)
        for x in range(w):
            px[x, y] = (r, g, b)
    return grad


def _round_mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Return an L-mode mask with rounded corners — used to clip the body."""
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255
    )
    return mask


def render_code_card(
    code: str,
    *,
    lang: str = "python",
    width: int = WIDTH,
    title: str | None = None,
) -> Image.Image:
    """Render ``code`` as a Carbon-style RGBA Image (caller decides where to paste).

    The returned image's height auto-fits the number of code lines.
    Long lines are NOT wrapped — callers are expected to keep snippets
    short (3-8 lines fits the screen real estate of a 1080×1920 Short).

    ``lang`` accepts any Pygments lexer alias; unknown languages fall
    back to plain text (no syntax highlighting, just monospace).
    """
    code = (code or "").rstrip("\n")
    if not code.strip():
        # Caller passed an empty snippet — return a 1×1 transparent so
        # downstream paste calls don't crash.
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))

    # 1. Tokenise
    try:
        lexer = get_lexer_by_name(lang, stripall=False)
    except ClassNotFound:
        try:
            lexer = get_lexer_by_name("text", stripall=False)
        except ClassNotFound:
            lexer = None

    lines = code.split("\n")
    font = _load_font(FONT_SIZE)
    body_h = _measure_height(lines, font)
    total_h = TITLE_BAR_HEIGHT + PADDING_TOP - TITLE_BAR_HEIGHT + body_h + PADDING_BOTTOM
    # PADDING_TOP already accounts for title bar; recompute cleanly:
    total_h = PADDING_TOP + body_h + PADDING_BOTTOM

    # 2. Background — gradient body with a darker title bar strip.
    body = _vertical_gradient((width, total_h), PALETTE["bg_top"], PALETTE["bg_bottom"])
    body_rgba = body.convert("RGBA")
    title_rgba = Image.new("RGBA", (width, TITLE_BAR_HEIGHT), PALETTE["title_bar"] + (255,))
    body_rgba.paste(title_rgba, (0, 0))

    # 3. Round the corners using a mask.
    mask = _round_mask((width, total_h), RADIUS)
    rounded = Image.new("RGBA", (width, total_h), (0, 0, 0, 0))
    rounded.paste(body_rgba, (0, 0), mask)

    # 4. Soft drop-shadow — rendered onto a slightly larger canvas.
    shadow_pad = SHADOW_BLUR * 2
    final_w = width + shadow_pad * 2
    final_h = total_h + shadow_pad * 2
    canvas = Image.new("RGBA", (final_w, final_h), (0, 0, 0, 0))
    shadow_layer = Image.new("RGBA", (final_w, final_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.rounded_rectangle(
        (shadow_pad, shadow_pad + 6,
         shadow_pad + width - 1, shadow_pad + total_h - 1 + 6),
        radius=RADIUS, fill=PALETTE["shadow"],
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(SHADOW_BLUR))
    canvas = Image.alpha_composite(canvas, shadow_layer)
    canvas.paste(rounded, (shadow_pad, shadow_pad), rounded)

    # 5. Traffic lights on the title bar.
    draw = ImageDraw.Draw(canvas)
    cy = shadow_pad + TITLE_BAR_HEIGHT // 2
    cx = shadow_pad + 32
    radius_dot = 11
    for color_key, dx in (("dot_red", 0), ("dot_yellow", 30), ("dot_green", 60)):
        draw.ellipse(
            (cx + dx - radius_dot, cy - radius_dot,
             cx + dx + radius_dot, cy + radius_dot),
            fill=PALETTE[color_key],
        )

    # Optional title text in the bar (e.g. "main.py").
    if title:
        title_font = _load_font(int(FONT_SIZE * 0.55))
        tw = draw.textlength(title, font=title_font)
        draw.text(
            (shadow_pad + (width - tw) // 2, cy - title_font.size // 2 - 2),
            title,
            font=title_font,
            fill=(180, 180, 200),
        )

    # 6. Draw code line by line.
    if lexer is None:
        # No-lexer path — render plain monochrome.
        y = shadow_pad + PADDING_TOP
        bbox = font.getbbox("Ag")
        line_h = bbox[3] - bbox[1]
        for ln in lines:
            draw.text(
                (shadow_pad + PADDING_X, y),
                ln,
                font=font,
                fill=PALETTE["text"],
            )
            y += line_h + LINE_SPACING_PX
    else:
        # Tokenise once; track which line we're on.
        tokens = list(lex(code, lexer))
        y = shadow_pad + PADDING_TOP
        x = shadow_pad + PADDING_X
        bbox = font.getbbox("Ag")
        line_h = bbox[3] - bbox[1]
        for tok_type, tok_text in tokens:
            if not tok_text:
                continue
            colour = _token_color(tok_type)
            # Newlines reset x and advance y.
            parts = tok_text.split("\n")
            for i, part in enumerate(parts):
                if part:
                    draw.text((x, y), part, font=font, fill=colour)
                    x += int(draw.textlength(part, font=font))
                if i != len(parts) - 1:
                    y += line_h + LINE_SPACING_PX
                    x = shadow_pad + PADDING_X
    return canvas


def render_to_png_bytes(code: str, **kwargs) -> bytes:
    """Convenience: render ``code`` and serialise to PNG bytes."""
    img = render_code_card(code, **kwargs)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_to_png_file(code: str, out_path: str | Path, **kwargs) -> Path:
    """Render and write a PNG file. Returns the absolute path."""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    img = render_code_card(code, **kwargs)
    img.save(p, format="PNG")
    return p
