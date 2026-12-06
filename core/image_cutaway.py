"""
Image cutaway overlays.

When the narrator says a "known" keyword — a programming language, a
library, a company, a tool — a small icon card pops onto the side of
the screen for ~0.7s. Uses Whisper word-level timestamps so the icon
lands exactly on the syllable.

Two-stage icon resolution:

  1. ``assets/icons/<icon_name>.png`` — preferred. User can drop real
     PNGs here and they're auto-picked up. Square, alpha-transparent
     PNG is ideal (any size; we scale to 200×200).
  2. **Monogram fallback** — colored circle with the first 1-3 letters
     of the keyword. Rendered programmatically in PIL so the feature
     works on day one without shipping any binary assets.

Trigger phrases live in ``assets/icons/_manifest.yaml``. Each entry:

    - icon: python
      label: PYTHON
      color: "#3776AB"
      aliases: [python, питон, питоновский]

Matching rules:

  - ASCII aliases ("python", "react") must match a word EXACTLY after
    normalisation (lowercase + strip punctuation). Avoids "react" →
    "reaction".
  - Cyrillic aliases ("питон", "докер") use prefix match so Russian
    case endings are forgiven ("питон" hits "питон", "питона",
    "питоном", "питоновский").

Module surface mirrors ``core/number_callout``: pure-PIL renderer,
moviepy clip creation kicked out to a caller-provided ``ImageClip``
factory so unit tests don't need moviepy installed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.logger import logger


# Tunable defaults — config flags can override at the call site.
DEFAULT_DURATION_S = 0.7
DEFAULT_MAX_PER_VIDEO = 4
DEFAULT_MIN_GAP_S = 3.0

# Card geometry (relative to a 1080×1920 portrait short — scales linearly).
_CARD_W_FRAC = 0.235     # ≈ 254 px
_CARD_H_FRAC = 0.165     # ≈ 317 px on 1920
_ICON_FRAC = 0.55        # icon takes 55% of the card width
_CARD_RIGHT_PAD_FRAC = 0.03   # right margin from the screen edge
_CARD_Y_FRAC = 0.34      # vertical anchor (top of card) ≈ upper-mid


# --------------- data model ---------------

@dataclass(frozen=True)
class Trigger:
    icon: str           # canonical id; used for filename / cache key
    label: str          # display text under the icon (uppercase, short)
    color: str          # hex accent color, used for monogram fallback
    aliases: tuple[str, ...]   # normalised match phrases


_CYR_RE = re.compile(r"[а-яё]", re.IGNORECASE)


def _is_cyrillic(s: str) -> bool:
    return bool(_CYR_RE.search(s))


def _norm(s: str) -> str:
    """Lowercase + strip punctuation. Keeps letters/digits/dot/hash."""
    return re.sub(r"[^\w.#+]+", "", (s or "").lower(), flags=re.UNICODE)


# --------------- manifest loading ---------------

def load_manifest(path: str | Path) -> list[Trigger]:
    """Read ``_manifest.yaml`` → list of triggers. Missing file → []."""
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:
        logger.warning(f"image_cutaway: manifest load failed ({e})")
        return []
    rows = data.get("triggers") or []
    out: list[Trigger] = []
    for row in rows:
        try:
            icon = str(row["icon"]).strip().lower()
            if not icon:
                continue
            label = str(row.get("label") or icon).strip().upper()[:18]
            color = str(row.get("color") or "#FFE800").strip()
            aliases_raw = row.get("aliases") or [icon]
            aliases = tuple(
                a for a in (_norm(x) for x in aliases_raw) if a
            )
            if not aliases:
                continue
            out.append(Trigger(icon=icon, label=label, color=color, aliases=aliases))
        except Exception as e:
            logger.debug(f"image_cutaway: skipping bad manifest row ({e})")
    return out


# --------------- matching ---------------

def _alias_hits_word(alias: str, word: str) -> bool:
    """Return True when ``alias`` should fire for ``word``.

    ASCII aliases need an exact match (otherwise "go" would fire on
    "going", "react" on "reaction"). Cyrillic aliases use prefix match
    so Russian morphology is forgiven without a full lemmatiser.
    """
    if not alias or not word:
        return False
    if _is_cyrillic(alias):
        return word.startswith(alias)
    return word == alias


def find_cutaway_moments(
    words: list[dict],
    manifest: list[Trigger],
    *,
    duration_s: float,
    skip_windows: list[tuple[float, float]] | None = None,
    max_per_video: int = DEFAULT_MAX_PER_VIDEO,
    min_gap_s: float = DEFAULT_MIN_GAP_S,
    cutaway_dur_s: float = DEFAULT_DURATION_S,
    exclude_icons: Iterable[str] | None = None,
) -> list[tuple[float, Trigger]]:
    """Walk word timings and schedule cutaway moments.

    Returns ordered ``[(start_t, trigger), ...]``. Each trigger fires
    at most once per video (first hit wins) so the same icon doesn't
    pop three times in a 20-second clip — that reads as a glitch.

    ``exclude_icons`` is a set of icon names that another overlay
    layer (e.g. the lower-third nameplate) has already reserved for
    itself — we skip those so the same brand doesn't appear twice in
    different visual styles at the same moment.
    """
    if not words or not manifest or duration_s <= 0:
        return []
    skip = list(skip_windows or [])
    used_triggers: set[str] = set(exclude_icons or ())
    placements: list[tuple[float, Trigger]] = []
    for w in words:
        norm_w = _norm(w.get("word", ""))
        if not norm_w:
            continue
        try:
            t = float(w.get("start", 0.0))
        except Exception:
            continue
        if t < 0 or t >= duration_s - cutaway_dur_s - 0.15:
            continue
        # Inside a skip window? (hook card, outro stack)
        cw_end = t + cutaway_dur_s
        if any(cw_end > s and t < e for s, e in skip):
            continue
        # Rate limit vs previous cutaway.
        if placements and (t - placements[-1][0]) < min_gap_s:
            continue
        # First trigger whose any alias matches wins.
        hit: Trigger | None = None
        for trig in manifest:
            if trig.icon in used_triggers:
                continue
            if any(_alias_hits_word(a, norm_w) for a in trig.aliases):
                hit = trig
                break
        if hit is None:
            continue
        used_triggers.add(hit.icon)
        placements.append((t, hit))
        if len(placements) >= max_per_video:
            break
    return placements


# --------------- icon resolution ---------------

def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = (h or "").lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (255, 232, 0)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (255, 232, 0)


def _monogram_letters(name: str) -> str:
    """Pick 1-3 letters representing ``name`` for the fallback icon.

    Splits on non-letters: "node.js" → "NJ", "openai" → "OA",
    "python" → "PY", "k8s" → "K8".
    """
    parts = [p for p in re.split(r"[^\w]+", name) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        p = parts[0]
        if len(p) <= 2:
            return p.upper()
        return p[:2].upper()
    return "".join(p[0] for p in parts[:3]).upper()


def _render_monogram(trigger: Trigger, *, size: int = 220) -> Image.Image:
    """Programmatic fallback icon: colored disc with a centred monogram."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    fill = _hex_to_rgb(trigger.color)
    try:
        draw.ellipse([4, 4, size - 4, size - 4], fill=fill + (255,))
    except Exception:
        draw.rectangle([4, 4, size - 4, size - 4], fill=fill + (255,))
    # Inner subtle ring for a "badge" look.
    try:
        draw.ellipse(
            [14, 14, size - 14, size - 14], outline=(255, 255, 255, 180), width=3,
        )
    except Exception:
        pass
    text = _monogram_letters(trigger.icon)
    fsize = int(size * (0.55 if len(text) <= 2 else 0.42))
    font = _load_font(fsize)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = (size - th) // 2 - bbox[1]
    # Drop shadow for contrast on bright colors.
    draw.text((tx + 2, ty + 2), text, font=font, fill=(0, 0, 0, 200))
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))
    return img


def resolve_icon_image(
    trigger: Trigger, *, icons_dir: str | Path, target: int = 220,
) -> Image.Image:
    """Resolve an icon image to display.

    Tries ``<icons_dir>/<icon>.png`` first. Falls back to a generated
    monogram so the feature renders something even when no PNG has
    been dropped into the folder yet.
    """
    p = Path(icons_dir) / f"{trigger.icon}.png"
    if p.exists():
        try:
            im = Image.open(p).convert("RGBA")
            im.thumbnail((target, target), Image.Resampling.LANCZOS)
            return im
        except Exception as e:
            logger.debug(f"image_cutaway: failed to load {p} ({e})")
    return _render_monogram(trigger, size=target)


# --------------- rendering ---------------

def render_cutaway_frame(
    trigger: Trigger,
    *,
    width: int,
    height: int,
    icon_img: Image.Image,
) -> np.ndarray:
    """Full-screen RGBA frame with the cutaway card on the right edge.

    Card layout (top to bottom): rounded dark-glass pill containing
    icon + label underneath. Sized off ``width``/``height`` so it
    scales with whatever frame size the composer is using.
    """
    card_w = int(width * _CARD_W_FRAC)
    card_h = int(height * _CARD_H_FRAC)
    pad_r = int(width * _CARD_RIGHT_PAD_FRAC)
    x = width - pad_r - card_w
    y = int(height * _CARD_Y_FRAC)

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Soft drop shadow under the card so it lifts off bright b-roll.
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    try:
        sdraw.rounded_rectangle(
            [x + 6, y + 8, x + card_w + 6, y + card_h + 8],
            radius=28, fill=(0, 0, 0, 160),
        )
    except AttributeError:
        sdraw.rectangle(
            [x + 6, y + 8, x + card_w + 6, y + card_h + 8], fill=(0, 0, 0, 160),
        )
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(8)))

    draw = ImageDraw.Draw(canvas)
    try:
        draw.rounded_rectangle(
            [x, y, x + card_w, y + card_h], radius=28,
            fill=(15, 17, 32, 235),
            outline=(255, 255, 255, 220), width=3,
        )
    except AttributeError:
        draw.rectangle([x, y, x + card_w, y + card_h], fill=(15, 17, 32, 235))

    # Accent stripe at the top of the card — uses the trigger's brand colour.
    stripe_h = max(6, card_h // 22)
    try:
        accent = _hex_to_rgb(trigger.color) + (255,)
        draw.rounded_rectangle(
            [x + 14, y + 10, x + card_w - 14, y + 10 + stripe_h],
            radius=stripe_h // 2, fill=accent,
        )
    except AttributeError:
        draw.rectangle(
            [x + 14, y + 10, x + card_w - 14, y + 10 + stripe_h],
            fill=_hex_to_rgb(trigger.color) + (255,),
        )

    # Icon — centred in upper portion of card.
    icon_target = int(card_w * _ICON_FRAC)
    if icon_img.size != (icon_target, icon_target):
        icon_img = icon_img.copy()
        icon_img.thumbnail((icon_target, icon_target), Image.Resampling.LANCZOS)
    iw, ih = icon_img.size
    ix = x + (card_w - iw) // 2
    iy = y + 10 + stripe_h + 18
    canvas.alpha_composite(icon_img, (ix, iy))

    # Label below the icon.
    label = (trigger.label or trigger.icon).upper()[:18]
    fsize = max(22, card_h // 9)
    font = _load_font(fsize)
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    lx = x + (card_w - tw) // 2
    ly = y + card_h - fsize - 22
    for dx in (-2, 0, 2):
        for dy in (-2, 0, 2):
            if dx or dy:
                draw.text((lx + dx, ly + dy), label, font=font, fill=(0, 0, 0, 220))
    draw.text((lx, ly), label, font=font, fill=(255, 255, 255, 255))

    return np.array(canvas)


# --------------- public API ---------------

@lru_cache(maxsize=1)
def _default_manifest_path() -> Path:
    # Resolved lazily to dodge import-time side effects.
    from config import settings
    return settings.PROJECT_ROOT / "assets" / "icons" / "_manifest.yaml"


@lru_cache(maxsize=1)
def _default_icons_dir() -> Path:
    from config import settings
    return settings.PROJECT_ROOT / "assets" / "icons"


def build_overlays(
    *,
    ImageClip,
    words: list[dict] | None,
    width: int,
    height: int,
    duration_s: float,
    cutaway_dur_s: float = DEFAULT_DURATION_S,
    max_per_video: int = DEFAULT_MAX_PER_VIDEO,
    min_gap_s: float = DEFAULT_MIN_GAP_S,
    skip_windows: list[tuple[float, float]] | None = None,
    manifest_path: str | Path | None = None,
    icons_dir: str | Path | None = None,
    exclude_icons: Iterable[str] | None = None,
):
    """Return moviepy ImageClips for each scheduled image cutaway.

    No-op (returns ``[]``) when there are no word timings, no
    manifest, or the manifest has no triggers — easy to drop into the
    composer behind a feature flag without runtime cost.
    """
    if not words or duration_s <= 0:
        return []
    mpath = Path(manifest_path) if manifest_path else _default_manifest_path()
    idir = Path(icons_dir) if icons_dir else _default_icons_dir()
    manifest = load_manifest(mpath)
    if not manifest:
        return []
    placements = find_cutaway_moments(
        words, manifest,
        duration_s=duration_s,
        skip_windows=skip_windows,
        max_per_video=max_per_video,
        min_gap_s=min_gap_s,
        cutaway_dur_s=cutaway_dur_s,
        exclude_icons=exclude_icons,
    )
    if not placements:
        return []

    clips = []
    for t, trig in placements:
        d = min(cutaway_dur_s, max(0.25, duration_s - t - 0.15))
        try:
            icon_img = resolve_icon_image(trig, icons_dir=idir)
            frame = render_cutaway_frame(
                trig, width=width, height=height, icon_img=icon_img,
            )
            clip = ImageClip(frame).set_start(t).set_duration(d)
            # Slight scale-in pop: 0.85 → 1.0 over the first 0.18s.
            try:
                from moviepy.video.fx.resize import resize as _resize
                pop_dur = min(0.18, d * 0.4)
                clip = clip.fx(
                    _resize,
                    lambda u, full=d, pd=pop_dur:
                        min(1.0, 0.85 + 0.15 * min(1.0, u / max(0.001, pd))),
                )
            except Exception:
                pass
            try:
                clip = clip.crossfadein(0.10).crossfadeout(0.20)
            except Exception:
                pass
            clips.append(clip)
        except Exception as e:
            logger.debug(f"image_cutaway: clip build failed at t={t} ({e})")
    if clips:
        logger.info(
            f"image_cutaway: placed {len(clips)} icon cutaway(s): "
            + ", ".join(f"{t:.1f}s={p.icon}" for t, p in placements[:len(clips)])
        )
    return clips


__all__ = [
    "Trigger",
    "load_manifest",
    "find_cutaway_moments",
    "resolve_icon_image",
    "render_cutaway_frame",
    "build_overlays",
]
