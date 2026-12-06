"""
Video Composer for AI Shorts Factory.
Builds 9:16 mp4 from: background video (Pexels) + audio + PIL subtitles.
Falls back to solid color if no background provided.
"""

import os
import re
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

# moviepy 1.0.3 uses removed Pillow constants -> alias them.
if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.Resampling.LANCZOS

from config import settings
from core.logger import logger
from core.step_timer import step as _step_timer


class VideoComposer:
    WIDTH = 1080
    HEIGHT = 1920
    BG_COLOR = (15, 15, 30)
    TEXT_COLOR = (255, 255, 255)
    OUTLINE_COLOR = (0, 0, 0)
    FONT_SIZE = 72
    MARGIN = 70
    DARKEN = 0.85  # 1.0 = no change. Lower = darker
    SUBTITLE_BOTTOM_OFFSET = 380  # px from bottom (TikTok-style)
    MUSIC_VOLUME = 0.15  # 0..1, ducked under voice
    HOOK_DURATION = 2.5  # seconds the big hook overlay is shown
    HOOK_FONT_SIZE = 110
    SFX_VOLUME = 0.35
    HOOK_ZOOM_START = 1.18   # zoom factor at t=0 on hook (1.0 = no zoom)
    HOOK_ZOOM_END = 1.0      # zoom factor when hook ends
    INTRO_SFX_VOLUME = 0.7   # bass-drop / whoosh on hook start
    PATTERN_INTERRUPT_ENABLED = True  # zoom-punch at every scene boundary

    def __init__(self):
        self.output_dir = settings.PROJECT_ROOT / "output" / "videos"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._font = None

    def _font_obj(self):
        if self._font:
            return self._font
        for name in ["arialbd.ttf", "arial.ttf", "segoeui.ttf", "calibrib.ttf"]:
            try:
                self._font = ImageFont.truetype(name, self.FONT_SIZE)
                return self._font
            except OSError:
                continue
        self._font = ImageFont.load_default()
        return self._font

    def _split_chunks(self, text: str, max_chars: int = 80) -> list:
        text = re.sub(r"\[[^\]]+\]", " ", text)
        text = re.sub(r"\*+", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        sentences = re.split(r"(?<=[.!?])\s+", text)
        chunks = []
        for s in sentences:
            if len(s) <= max_chars:
                chunks.append(s)
            else:
                cur = ""
                for w in s.split():
                    if len(cur) + len(w) + 1 > max_chars:
                        chunks.append(cur.strip())
                        cur = w
                    else:
                        cur += " " + w
                if cur.strip():
                    chunks.append(cur.strip())
        return [c for c in chunks if c]

    def _wrap_lines(self, text, font, max_width):
        words = text.split()
        lines, cur = [], ""
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        for w in words:
            test = (cur + " " + w).strip()
            bbox = draw.textbbox((0, 0), test, font=font)
            if bbox[2] - bbox[0] <= max_width:
                cur = test
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines

    def _render_subtitle_rgba(self, text: str) -> np.ndarray:
        """Transparent PNG with subtitle text only."""
        # Strip emoji/unsupported glyphs so arialbd doesn't render them as
        # empty □ squares (a common issue on Windows with color emoji fonts).
        text = self._strip_emoji(text)
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        font = self._font_obj()

        max_text_w = self.WIDTH - 2 * self.MARGIN
        lines = self._wrap_lines(text, font, max_text_w)
        line_h = font.size + 14
        total_h = line_h * len(lines)
        # Position near the bottom: TikTok-style
        y = self.HEIGHT - self.SUBTITLE_BOTTOM_OFFSET - total_h

        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            w = bbox[2] - bbox[0]
            x = (self.WIDTH - w) // 2
            for dx in (-4, -2, 0, 2, 4):
                for dy in (-4, -2, 0, 2, 4):
                    if dx or dy:
                        draw.text((x + dx, y + dy), line, font=font, fill=(0, 0, 0, 255))
            draw.text((x, y), line, font=font, fill=(255, 255, 0, 255))
            y += line_h
        arr = np.array(img)
        return arr

    def _render_solid_frame(self) -> np.ndarray:
        return np.array(Image.new("RGB", (self.WIDTH, self.HEIGHT), self.BG_COLOR))

    @staticmethod
    def _ensure_rgb(arr: np.ndarray) -> np.ndarray:
        """Centralized helper to ensure image frames are RGB (3-channel).
        Available if explicit RGB conversion is needed without mask handling."""
        if isinstance(arr, np.ndarray) and arr.ndim == 3 and arr.shape[2] == 4:
            return arr[:, :, :3]
        return arr

    def _load_clip(self, path: str, duration: float, *, punch: bool = True):
        from moviepy.editor import VideoFileClip
        import moviepy.video.fx.all as vfx

        clip = VideoFileClip(path).without_audio()
        clip = clip.resize(height=self.HEIGHT)
        if clip.w < self.WIDTH:
            clip = clip.resize(width=self.WIDTH)
        x_center = clip.w / 2
        clip = clip.crop(
            x1=x_center - self.WIDTH / 2,
            x2=x_center + self.WIDTH / 2,
            y1=0,
            y2=self.HEIGHT,
        )
        if clip.duration < duration:
            clip = clip.fx(vfx.loop, duration=duration)
        else:
            clip = clip.subclip(0, duration)
        clip = clip.fx(vfx.colorx, self.DARKEN)
        # Pattern-interrupt: a quick zoom-punch on the first ~0.25s.
        # Burns ~30ms/frame on ~7 frames per scene boundary = negligible cost,
        # but the visual "snap" at every scene cut significantly raises AVD on
        # YT Shorts (mirrors what top creators do manually in CapCut/Premiere).
        if punch and getattr(self.__class__, "PATTERN_INTERRUPT_ENABLED", True):
            clip = self._apply_zoom_punch(clip)
        return clip

    def _load_clip_from(self, clip, duration: float, *, punch: bool = True):
        """Same shape as `_load_clip` but takes an already-loaded VideoClip
        (e.g. a subclip from a different time-offset). Used by `rapid_cut`."""
        import moviepy.video.fx.all as vfx
        clip = clip.without_audio()
        clip = clip.resize(height=self.HEIGHT)
        if clip.w < self.WIDTH:
            clip = clip.resize(width=self.WIDTH)
        x_center = clip.w / 2
        clip = clip.crop(
            x1=x_center - self.WIDTH / 2,
            x2=x_center + self.WIDTH / 2,
            y1=0, y2=self.HEIGHT,
        )
        if clip.duration < duration:
            clip = clip.fx(vfx.loop, duration=duration)
        else:
            clip = clip.subclip(0, duration)
        clip = clip.fx(vfx.colorx, self.DARKEN)
        if punch and getattr(self.__class__, "PATTERN_INTERRUPT_ENABLED", True):
            clip = self._apply_zoom_punch(clip)
        return clip

    def _apply_zoom_punch(self, clip, punch_dur: float = 0.25, amount: float = 0.12):
        """Apply a brief ease-out zoom at the very start of the clip."""
        from PIL import Image as _I

        def fl(gf, t):
            frame = gf(t)
            if t >= punch_dur:
                return frame
            # Quadratic ease-out: peak zoom at t=0, fades to 0 at t=punch_dur.
            progress = t / punch_dur
            ease = (1.0 - progress) ** 2
            scale = 1.0 + amount * ease
            if scale <= 1.001:
                return frame
            h, w = frame.shape[:2]
            cw, ch = max(1, int(w / scale)), max(1, int(h / scale))
            x0, y0 = (w - cw) // 2, (h - ch) // 2
            cropped = frame[y0:y0 + ch, x0:x0 + cw]
            return np.array(_I.fromarray(cropped).resize((w, h), _I.BILINEAR))

        return clip.fl(fl)

    def _fit_font(self, words_window, max_width: int, gap: int):
        """Find largest font size where all words fit on one line."""
        from PIL import ImageFont as _IF
        size = self.FONT_SIZE
        while size >= 32:
            for name in ["arialbd.ttf", "arial.ttf", "segoeui.ttf", "calibrib.ttf"]:
                try:
                    font = _IF.truetype(name, size)
                    break
                except OSError:
                    font = None
            if font is None:
                font = _IF.load_default()
                return font, [0] * len(words_window)
            draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
            widths = [draw.textbbox((0, 0), w, font=font)[2] for w in words_window]
            total = sum(widths) + gap * (len(words_window) - 1)
            if total <= max_width:
                return font, widths
            size -= 6
        return font, widths  # smallest tried

    @staticmethod
    def _strip_emoji(text: str) -> str:
        """Remove characters outside the Basic Latin/Cyrillic/punctuation ranges.
        Prevents emoji & other unsupported glyphs rendering as □ squares with
        the regular arialbd font."""
        if not text:
            return text
        out_chars = []
        for ch in text:
            cp = ord(ch)
            # Keep ASCII, Cyrillic, Latin Supplement, punctuation, digits, whitespace.
            if (
                cp < 0x80
                or 0x0400 <= cp <= 0x04FF      # Cyrillic
                or 0x0500 <= cp <= 0x052F      # Cyrillic supplement
                or cp in (0x2014, 0x2013, 0x2010, 0x2026, 0x00AB, 0x00BB, 0x201C, 0x201D, 0x2018, 0x2019)
            ):
                out_chars.append(ch)
        return "".join(out_chars)

    @staticmethod
    def _is_emphasis(word: str) -> bool:
        """Heuristic: should this word land with extra visual weight (color/size)?

        Trues:
          * Pure-digit / contains a number / percentage ("87%", "3x", "100")
          * ALL-CAPS tokens of >=3 letters ("ВСЕ", "НИКОГДА")
          * Curated emphasis stems: "никогда", "всегда", "только", "впервые",
            "именно", "забудь", "забудьте", "теперь", "сразу"
        Falses for tiny tokens like "5" alone are kept emphasised because numbers
        are exactly the words MrBeast-style edits highlight.
        """
        if not word:
            return False
        w = word.strip().rstrip(".,!?;:»\"'")
        if not w:
            return False
        # 1) Numbers / percentages.
        if any(ch.isdigit() for ch in w):
            return True
        # 2) ALL-CAPS run.
        letters = [c for c in w if c.isalpha()]
        if len(letters) >= 3 and all(c == c.upper() for c in letters):
            return True
        # 3) Curated emphasis stems (case-insensitive).
        EMPHASIS_STEMS = (
            "никогда", "всегда", "только", "впервые", "именно",
            "забудь", "забудьте", "теперь", "сразу", "никто",
            "everyone", "never", "always", "only", "finally",
        )
        wl = w.lower()
        if any(wl.startswith(s) for s in EMPHASIS_STEMS):
            return True
        return False

    def _render_karaoke_window(self, words_window, current_idx_in_window, *, kinetic_scale=1.0):
        """Render N words on one line (TikTok-style: dark pill band + yellow active word).

        kinetic_scale: when > 1.0 the active word is drawn with a font
        ``kinetic_scale`` times larger, centred on the same cell. This
        creates the "scale-pop" effect used by Hormozi / MrBeast.
        """
        words_window = [self._strip_emoji(w) for w in words_window]
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")
        gap = 22
        max_w = self.WIDTH - 2 * self.MARGIN
        font, widths = self._fit_font(words_window, max_w, gap)

        total_w = sum(widths) + gap * (len(words_window) - 1)
        x = (self.WIDTH - total_w) // 2
        y = self.HEIGHT - self.SUBTITLE_BOTTOM_OFFSET - font.size

        # Rounded dark pill behind the whole line for readability on any background.
        pad_x, pad_y = 36, 18
        pill_x0 = x - pad_x
        pill_y0 = y - pad_y
        pill_x1 = x + total_w + pad_x
        pill_y1 = y + font.size + pad_y
        r = 26
        try:
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=r, fill=(0, 0, 0, 170),
            )
        except AttributeError:
            # Pillow < 8.2 has no rounded_rectangle — fall back to plain rect.
            draw.rectangle([pill_x0, pill_y0, pill_x1, pill_y1], fill=(0, 0, 0, 170))

        # AF — semantic colour for the active word: warning/win/proper/number
        # /emphasis/plain → distinct palette entries. Falls back to legacy
        # binary emphasis when the keyword module is unavailable / disabled.
        kw_lists = None
        if getattr(settings, "KEYWORD_COLOR_ENABLED", True):
            try:
                from core.keyword_palette import _load as _kw_load
                kw_lists = _kw_load()
            except Exception as e:
                logger.debug(f"keyword_palette load failed ({e})")
                kw_lists = None

        cur_x = x
        for i, (w, ww) in enumerate(zip(words_window, widths)):
            is_active = i == current_idx_in_window
            color = None
            cap_fill = None
            if is_active and kw_lists is not None:
                try:
                    from core.keyword_palette import color_for as _kw_color
                    color, cap_fill = _kw_color(w, lists=kw_lists)
                except Exception:
                    color = None
            if color is None:
                # Legacy fallback: orange-red for emphasis, yellow otherwise.
                is_emphasis_active = is_active and self._is_emphasis(w)
                if is_emphasis_active:
                    color = (255, 80, 50, 255)
                    cap_fill = (255, 80, 50, 110)
                elif is_active:
                    color = (255, 232, 0, 255)
                    cap_fill = (34, 211, 238, 90)
                else:
                    color = (255, 255, 255, 255)
                    cap_fill = None
            if not is_active:
                # Inactive words are always plain white, no capsule.
                cap_fill = None
            if cap_fill is not None:
                hi_pad_x, hi_pad_y = 14, 6
                try:
                    draw.rounded_rectangle(
                        [cur_x - hi_pad_x, y - hi_pad_y,
                         cur_x + ww + hi_pad_x, y + font.size + hi_pad_y],
                        radius=18, fill=cap_fill,
                    )
                except AttributeError:
                    pass
            # Caption polish: lift the ACTIVE word a few pixels so it "pops"
            # off the line — pure visual cue, no layout impact on neighbours.
            lift = 8 if (is_active and getattr(settings, "CAPTION_LIFT_ENABLED", True)) else 0
            wy = y - lift
            # Kinetic Captions: scale-pop for accent words — render the
            # active word with a larger font centred on the same cell.
            draw_font = font
            draw_x = cur_x
            if is_active and kinetic_scale > 1.001:
                try:
                    from PIL import ImageFont as _IF
                    _ks = max(font.size + 2, int(font.size * kinetic_scale))
                    for _fn in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
                        try:
                            draw_font = _IF.truetype(_fn, _ks)
                            break
                        except OSError:
                            draw_font = font
                    _sb = draw.textbbox((0, 0), w, font=draw_font)
                    _sw = _sb[2] - _sb[0]
                    draw_x = cur_x + (ww - _sw) // 2
                    wy -= (_ks - font.size) // 2
                except Exception:
                    draw_font = font
                    draw_x = cur_x
            # Thin stroke + glyph (the pill already gives contrast, so 2px is enough).
            for dx in (-2, 0, 2):
                for dy in (-2, 0, 2):
                    if dx or dy:
                        draw.text((draw_x + dx, wy + dy), w, font=draw_font, fill=(0, 0, 0, 255))
            draw.text((draw_x, wy), w, font=draw_font, fill=color)
            cur_x += ww + gap
        return np.array(img)

    def _render_stop_scroll_frame(self, text: str) -> np.ndarray:
        """Render a high-saturation stop-scroll frame: full-bleed bright
        background + giant bold text. Designed to play for ~0.4s BEFORE the
        main video, when the viewer is mid-scroll and hasn't yet heard
        anything. Visual punch alone has to halt the thumb.
        """
        from PIL import ImageFont as _IF
        # Saturated palette — picked at random per video for feed variety.
        import random as _r
        palettes = [
            (255, 60, 60),    # vivid red
            (255, 140, 0),    # orange
            (255, 215, 0),    # bright yellow (text turns black on this)
            (16, 185, 129),   # emerald
            (37, 99, 235),    # vivid blue
            (236, 72, 153),   # hot pink
            (139, 92, 246),   # violet
        ]
        bg = _r.choice(palettes)
        # Decide text colour by background luminance — bright bgs need black,
        # dark bgs need white, for max contrast.
        lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
        text_fill = (0, 0, 0, 255) if lum > 170 else (255, 255, 255, 255)
        stroke_fill = (255, 255, 255, 255) if text_fill[0] == 0 else (0, 0, 0, 255)

        img = Image.new("RGB", (self.WIDTH, self.HEIGHT), bg)
        draw = ImageDraw.Draw(img)

        text = (text or "").strip().rstrip(".!?…")
        text = text[:80] if text else "Слушайте"
        # Aggressive shrink-to-fit: start at 200pt, shrink until height fits.
        size = 200
        font = None
        max_w = self.WIDTH - 80
        max_h = self.HEIGHT - 320
        while size >= 60:
            for name in ("arialbd.ttf", "arial.ttf", "segoeui.ttf"):
                try:
                    font = _IF.truetype(name, size)
                    break
                except OSError:
                    font = None
            if font is None:
                font = _IF.load_default()
                break
            lines = self._wrap_lines(text, font, max_w)
            line_h = size + 24
            if line_h * len(lines) <= max_h and len(lines) <= 4:
                break
            size -= 12

        lines = self._wrap_lines(text, font, max_w)
        line_h = size + 24
        total_h = line_h * len(lines)
        y = (self.HEIGHT - total_h) // 2

        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            w = bbox[2] - bbox[0]
            x = (self.WIDTH - w) // 2
            # Thick stroke for legibility on any palette.
            for dx in range(-6, 7, 2):
                for dy in range(-6, 7, 2):
                    if dx or dy:
                        draw.text((x + dx, y + dy), line, font=font, fill=stroke_fill)
            draw.text((x, y), line, font=font, fill=text_fill)
            y += line_h
        return np.array(img)

    def _render_hook(self, text: str) -> np.ndarray:
        """Big bold centered hook for first seconds.

        Renders the hook on a semi-transparent dark "card" backdrop so
        the yellow text stays legible regardless of B-roll content. The
        old stroke-only approach mushed out on bright stock clips —
        bright sky / lab equipment / glass-morphism bg made the hook
        nearly invisible despite a 5×5 stroke grid. The backdrop fixes
        that without losing the hook's "big bold" feel.
        """
        from PIL import ImageFont as _IF
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Pick font with shrink-to-fit
        text = text.strip().rstrip(".") if text else ""
        text = text[:120]
        size = self.HOOK_FONT_SIZE
        max_w = self.WIDTH - 100
        font = None
        while size >= 60:
            for name in ["arialbd.ttf", "arial.ttf", "segoeui.ttf"]:
                try:
                    font = _IF.truetype(name, size)
                    break
                except OSError:
                    font = None
            if font is None:
                font = _IF.load_default()
                break
            lines = self._wrap_lines(text, font, max_w)
            line_h = size + 18
            total_h = line_h * len(lines)
            if total_h <= self.HEIGHT - 400 and len(lines) <= 5:
                break
            size -= 8
        lines = self._wrap_lines(text, font, max_w)
        line_h = size + 18
        total_h = line_h * len(lines)
        y = (self.HEIGHT - total_h) // 2 - 100  # slightly above center

        # --- Backdrop card -----------------------------------------
        # Compute the tightest bounding box around all lines and draw
        # a rounded rect underneath at 70% black alpha. Padding is
        # generous (top: 28px, sides: 36px) so the card reads as a
        # deliberate design element rather than a bug.
        max_line_w = 0
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            max_line_w = max(max_line_w, bbox[2] - bbox[0])
        if max_line_w > 0:
            pad_x, pad_y = 36, 28
            card_x0 = (self.WIDTH - max_line_w) // 2 - pad_x
            card_y0 = y - pad_y
            card_x1 = card_x0 + max_line_w + 2 * pad_x
            card_y1 = y + total_h + pad_y - 18  # subtract last line gap
            radius = min(36, (card_y1 - card_y0) // 4)
            try:
                draw.rounded_rectangle(
                    (card_x0, card_y0, card_x1, card_y1),
                    radius=radius,
                    fill=(0, 0, 0, 178),  # 70% opaque black
                )
            except AttributeError:
                draw.rectangle(
                    (card_x0, card_y0, card_x1, card_y1),
                    fill=(0, 0, 0, 178),
                )

        # --- Text on top -------------------------------------------
        # Stroke is now lighter (3×3 grid instead of 5×5) — the
        # backdrop carries most of the contrast, the stroke only
        # softens the edges so the yellow doesn't bloom on the dark.
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            w = bbox[2] - bbox[0]
            x = (self.WIDTH - w) // 2
            for dx in (-2, 0, 2):
                for dy in (-2, 0, 2):
                    if dx or dy:
                        draw.text(
                            (x + dx, y + dy), line, font=font,
                            fill=(0, 0, 0, 255),
                        )
            draw.text((x, y), line, font=font, fill=(255, 235, 0, 255))
            y += line_h
        arr = np.array(img)
        return arr

    def _hook_text_from_script(self, script: str) -> str:
        cleaned = re.sub(r"\[[^\]]+\]", " ", script)
        cleaned = re.sub(r"\*+", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        m = re.match(r"(.+?[.!?])\s", cleaned + " ")
        return (m.group(1) if m else cleaned[:80]).strip()

    def _build_karaoke_clips(self, words: list, duration: float, ImageClip):
        """Render karaoke captions as ONE composited layer with a make_frame
        callback, instead of N separate ImageClips.

        Why: each ImageClip in CompositeVideoClip is checked for activity
        on every output frame and alpha-blended in pure-Python PIL. With
        78+ word clips that overhead alone dominates compose. Collapsing
        them into a single VideoClip + per-time lookup drops the layer
        count from ~80 to 1, gaining ~30-40% on compose.write.

        Each frame is precomputed (only ~ceil(N/3) unique window renders)
        and cached. RGB and alpha are returned as separate VideoClips so
        moviepy treats it as a transparent overlay.

        Set `KARAOKE_UNIFIED_LAYER=False` in .env to revert to the legacy
        N-clip mode (kept inline below for fallback).
        """
        if not getattr(settings, "KARAOKE_UNIFIED_LAYER", True):
            return self._build_karaoke_clips_legacy(words, duration, ImageClip)

        from moviepy.editor import VideoClip

        WINDOW = 3
        # Pre-render every unique window frame (one per `WINDOW` words).
        # Each frame is RGBA np.ndarray[H, W, 4].
        unique_frames: list[np.ndarray] = []
        # active_ranges = sorted list of (start, end, frame_idx, kinetic_tag).
        active_ranges: list[tuple[float, float, int, str]] = []

        # Kinetic Captions: classify words once for scale-pop rendering.
        _kinetic_on = getattr(settings, "KINETIC_CAPTIONS_ENABLED", True)
        _kc_classify = None
        _kw_lists = None
        if _kinetic_on:
            try:
                from core.kinetic_captions import classify_word as _kcw
                _kc_classify = _kcw
                try:
                    from core.keyword_palette import _load as _kwl
                    _kw_lists = _kwl()
                except Exception:
                    pass
            except Exception:
                _kinetic_on = False

        _ks_factor = float(getattr(settings, "KINETIC_SCALE_POP", 1.25))
        _KINETIC_TAGS = frozenset({"warning", "win", "number", "emphasis", "proper"})

        n = len(words)
        for i, w in enumerate(words):
            start = max(0.0, float(w["start"]))
            end = float(w["end"])
            if end <= start:
                end = start + 0.15
            if start >= duration:
                break
            end = min(end, duration)

            window_start = (i // WINDOW) * WINDOW
            window_words = [
                w2["word"] for w2 in words[window_start:window_start + WINDOW]
            ]
            current_in_window = i - window_start

            # Classify the active word for kinetic effects.
            k_tag = "plain"
            k_scale = 1.0
            if _kinetic_on and _kc_classify is not None:
                try:
                    active_w = window_words[current_in_window] if current_in_window < len(window_words) else ""
                    k_tag = _kc_classify(active_w, kw_lists=_kw_lists)
                    if k_tag in _KINETIC_TAGS:
                        k_scale = _ks_factor
                except Exception:
                    pass

            frame = self._render_karaoke_window(
                window_words, current_in_window, kinetic_scale=k_scale,
            )
            # `frame` is an HxWx4 uint8 numpy array (RGBA from PIL).
            unique_frames.append(frame)
            active_ranges.append((start, end, len(unique_frames) - 1, k_tag))

        if not active_ranges:
            return []

        active_ranges.sort(key=lambda r: r[0])
        starts = [r[0] for r in active_ranges]
        ends = [r[1] for r in active_ranges]
        frame_indices = [r[2] for r in active_ranges]
        word_tags = [r[3] for r in active_ranges]
        # Do any words have time-dependent kinetic effects?
        _has_kinetic_anim = _kinetic_on and any(t != "plain" for t in word_tags)

        import bisect
        H, W = self.HEIGHT, self.WIDTH
        _BLANK_RGB = np.zeros((H, W, 3), dtype=np.uint8)
        _BLANK_MASK = np.zeros((H, W), dtype=np.float32)

        def _lookup(t: float) -> tuple[int, str, float] | tuple[None, None, None]:
            # Largest start ≤ t, then check that t < its end.
            i = bisect.bisect_right(starts, t) - 1
            if i < 0 or t >= ends[i]:
                return None, None, None
            return frame_indices[i], word_tags[i], starts[i]

        # Lazy-import kinetic compute once (avoid per-frame import overhead).
        _kp_compute = None
        if _has_kinetic_anim:
            try:
                from core.kinetic_captions import compute_kinetic_params as _kpc
                _kp_compute = _kpc
            except Exception:
                _has_kinetic_anim = False

        def _apply_kinetic(frame_data: np.ndarray, tag: str, t: float, w_start: float) -> np.ndarray:
            """Apply bounce/wiggle/color-pulse via cheap numpy ops."""
            if not _has_kinetic_anim or tag == "plain" or _kp_compute is None:
                return frame_data
            try:
                params = _kp_compute(tag=tag, t_local=t - w_start)
                result = frame_data
                # Bounce (dy) — vertical shift via slicing.
                shift_y = int(params.dy)
                if shift_y != 0:
                    result = np.roll(result, shift_y, axis=0)
                # Wiggle (dx) — horizontal shift.
                shift_x = int(params.dx)
                if shift_x != 0:
                    result = np.roll(result, shift_x, axis=1)
                # Color pulse — brightness multiplier on RGB.
                if abs(params.color_mult - 1.0) > 0.01 and result.ndim == 3 and result.shape[2] >= 3:
                    result = np.clip(result.astype(np.float32) * params.color_mult, 0, 255).astype(np.uint8)
                return result
            except Exception:
                return frame_data

        def _make_rgb(t: float) -> np.ndarray:
            idx, tag, w_start = _lookup(t)
            if idx is None:
                return _BLANK_RGB
            rgb = unique_frames[idx][:, :, :3]
            return _apply_kinetic(rgb, tag, t, w_start)

        def _make_mask(t: float) -> np.ndarray:
            idx, tag, w_start = _lookup(t)
            if idx is None:
                return _BLANK_MASK
            mask = unique_frames[idx][:, :, 3].astype(np.float32) / 255.0
            if _has_kinetic_anim and tag != "plain":
                try:
                    params = _kp_compute(tag=tag, t_local=t - w_start)
                    sy, sx = int(params.dy), int(params.dx)
                    if sy != 0:
                        mask = np.roll(mask, sy, axis=0)
                    if sx != 0:
                        mask = np.roll(mask, sx, axis=1)
                except Exception:
                    pass
            return mask

        rgb_clip = VideoClip(make_frame=_make_rgb, duration=duration)
        mask_clip = VideoClip(
            make_frame=_make_mask, duration=duration, ismask=True,
        )
        rgb_clip = rgb_clip.set_mask(mask_clip)
        logger.info(
            f"Karaoke: unified layer ({len(active_ranges)} active ranges, "
            f"{len(unique_frames)} unique frames cached)"
        )
        return [rgb_clip]

    def _build_karaoke_clips_legacy(self, words: list, duration: float, ImageClip):
        """Original N-clip mode. Kept for fallback via KARAOKE_UNIFIED_LAYER=False."""
        WINDOW = 3
        clips = []
        for i, w in enumerate(words):
            start = max(0.0, float(w["start"]))
            end = float(w["end"])
            if end <= start:
                end = start + 0.15
            if start >= duration:
                break
            end = min(end, duration)

            window_start = (i // WINDOW) * WINDOW
            window_words = [w2["word"] for w2 in words[window_start:window_start + WINDOW]]
            current_in_window = i - window_start
            frame = self._render_karaoke_window(window_words, current_in_window)
            if frame.shape[2] == 4:
                frame_rgb = frame[:, :, :3]
                alpha = frame[:, :, 3] / 255.0
                clip = ImageClip(frame_rgb).set_mask(ImageClip(alpha, ismask=True))
            else:
                clip = ImageClip(frame)
            
            clip = clip.set_start(start).set_duration(end - start)
            if getattr(settings, "CAPTION_FADE_ENABLED", True):
                fade = min(0.06, max(0.0, (end - start) * 0.33))
                if fade > 0.01:
                    try:
                        clip = clip.crossfadein(fade)
                    except Exception:
                        pass
            clips.append(clip)
        logger.info(f"Karaoke: {len(clips)} word clips (legacy mode)")
        return clips

    def _render_emoji(self, emoji: str, size: int = 220) -> "np.ndarray":
        """Render emoji on transparent canvas at top-center, with shadow."""
        from PIL import ImageFont as _IF
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Color emoji font on Windows.
        font = None
        for name in ["seguiemj.ttf", "NotoColorEmoji.ttf", "AppleColorEmoji.ttf"]:
            try:
                font = _IF.truetype(name, size)
                break
            except OSError:
                continue
        if font is None:
            font = _IF.load_default()
        try:
            bbox = draw.textbbox((0, 0), emoji, font=font, embedded_color=True)
        except TypeError:
            bbox = draw.textbbox((0, 0), emoji, font=font)
        w = bbox[2] - bbox[0]; h = bbox[3] - bbox[1]
        x = (self.WIDTH - w) // 2
        y = int(self.HEIGHT * 0.28)
        try:
            draw.text((x, y), emoji, font=font, embedded_color=True)
        except TypeError:
            draw.text((x, y), emoji, font=font, fill=(255, 255, 255, 255))
        arr = np.array(img)
        return arr

    def _render_subscribe_overlay(self) -> "np.ndarray":
        """
        Pulse-style red SUBSCRIBE pill with channel handle.
        Shown briefly mid-video and again near the end → measurable sub-rate lift.
        """
        from PIL import ImageFont as _IF
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        handle = (getattr(settings, "CHANNEL_HANDLE", None) or "@aidevshorts").strip()
        if not handle.startswith("@"):
            handle = "@" + handle

        # Pill geometry (top-third, doesn't compete with subtitles at bottom).
        pill_text = "SUBSCRIBE"
        try:
            pill_font = _IF.truetype("arialbd.ttf", 56)
            handle_font = _IF.truetype("arialbd.ttf", 44)
        except OSError:
            pill_font = _IF.load_default()
            handle_font = _IF.load_default()

        pb = draw.textbbox((0, 0), pill_text, font=pill_font)
        pw = pb[2] - pb[0]
        ph = pb[3] - pb[1]
        pad_x, pad_y = 56, 28
        pill_w = pw + pad_x * 2
        pill_h = ph + pad_y * 2
        # Place near top-center.
        cx = self.WIDTH // 2
        cy = int(self.HEIGHT * 0.18)
        x0 = cx - pill_w // 2
        y0 = cy - pill_h // 2

        # Red rounded pill (YouTube brand red).
        draw.rounded_rectangle(
            (x0, y0, x0 + pill_w, y0 + pill_h),
            radius=pill_h // 2,
            fill=(204, 0, 0, 235),
            outline=(255, 255, 255, 255),
            width=4,
        )
        draw.text((x0 + pad_x, y0 + pad_y - pb[1]), pill_text,
                  font=pill_font, fill=(255, 255, 255, 255))

        # Channel handle below pill, with shadow.
        hb = draw.textbbox((0, 0), handle, font=handle_font)
        hw = hb[2] - hb[0]
        hx = cx - hw // 2
        hy = y0 + pill_h + 18
        for dx in (-2, 2):
            for dy in (-2, 2):
                draw.text((hx + dx, hy + dy), handle, font=handle_font, fill=(0, 0, 0, 220))
        draw.text((hx, hy), handle, font=handle_font, fill=(255, 255, 255, 255))

        arr = np.array(img)
        # Convert RGBA to RGB for ImageClip compatibility
        if arr.shape[2] == 4:
            arr = arr[:, :, :3]
        return arr

    def _render_outro(self, teaser: str) -> "np.ndarray":
        """Last-second card: dark gradient + label + teaser + arrow.

        Reads optional `_outro_label` (overrides default "ДАЛЬШЕ") and
        `_outro_cta` (extra magenta line under the arrow, e.g. "ПОДПИШИСЬ").
        """
        from PIL import ImageFont as _IF
        # Strip emoji so PIL doesn't render □ squares with arialbd.
        teaser = self._strip_emoji(teaser or "")
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Vertical gradient: transparent on top, opaque at bottom-third.
        for yy in range(self.HEIGHT):
            t = max(0.0, (yy - self.HEIGHT * 0.45) / (self.HEIGHT * 0.55))
            a = int(min(220, 220 * t))
            draw.line([(0, yy), (self.WIDTH, yy)], fill=(8, 10, 24, a))
        # Label — defaults to "ДАЛЬШЕ" but pipeline can override (e.g. "ЧАСТЬ 3 ЗАВТРА").
        label = self._strip_emoji(getattr(self, "_outro_label", "") or "ДАЛЬШЕ").upper()[:24]
        try:
            lf = _IF.truetype("arialbd.ttf", 64)
        except OSError:
            lf = _IF.load_default()
        lb = draw.textbbox((0, 0), label, font=lf)
        lw = lb[2] - lb[0]
        ly = int(self.HEIGHT * 0.62)
        lx = (self.WIDTH - lw) // 2
        draw.text((lx, ly), label, font=lf, fill=(34, 211, 238, 255))  # cyan

        # Teaser text — shrink to fit 2 lines.
        size = 90
        font = None
        max_w = self.WIDTH - 140
        while size >= 48:
            try:
                font = _IF.truetype("arialbd.ttf", size)
            except OSError:
                font = _IF.load_default()
                break
            lines = self._wrap_lines(teaser, font, max_w)
            if len(lines) <= 2:
                break
            size -= 8
        lines = self._wrap_lines(teaser, font, max_w)
        ty = ly + 90
        for line in lines:
            tb = draw.textbbox((0, 0), line, font=font)
            tw = tb[2] - tb[0]
            tx = (self.WIDTH - tw) // 2
            for dx in (-3, 0, 3):
                for dy in (-3, 0, 3):
                    if dx or dy:
                        draw.text((tx + dx, ty + dy), line, font=font, fill=(0, 0, 0, 255))
            draw.text((tx, ty), line, font=font, fill=(255, 255, 255, 255))
            ty += size + 14

        # Arrow / swipe hint. The "^" caret looked odd on some Android renderers
        # (showed up as a "J"-like glyph). Plain word "СВАЙП ВВЕРХ" reads
        # unambiguously and renders cleanly in arialbd without any emoji font.
        arrow = "СВАЙП ВВЕРХ"
        try:
            af = _IF.truetype("arialbd.ttf", 56)
        except OSError:
            af = lf
        ab = draw.textbbox((0, 0), arrow, font=af)
        aw = ab[2] - ab[0]
        ax = (self.WIDTH - aw) // 2
        ay = ty + 30
        draw.text((ax, ay), arrow, font=af, fill=(236, 72, 153, 255))  # magenta

        # Optional CTA line (e.g. "ПОДПИШИСЬ — НЕ ПРОПУСТИ ЧАСТЬ N+1").
        cta = self._strip_emoji((getattr(self, "_outro_cta", "") or "").strip()).upper()[:60]
        if cta:
            try:
                cf = _IF.truetype("arialbd.ttf", 48)
            except OSError:
                cf = af
            cb = draw.textbbox((0, 0), cta, font=cf)
            cw = cb[2] - cb[0]
            cx = (self.WIDTH - cw) // 2
            cy = ay + 80
            for dx in (-2, 0, 2):
                for dy in (-2, 0, 2):
                    if dx or dy:
                        draw.text((cx + dx, cy + dy), cta, font=cf, fill=(0, 0, 0, 255))
            draw.text((cx, cy), cta, font=cf, fill=(255, 232, 0, 255))  # bright yellow
        arr = np.array(img)
        # Convert RGBA to RGB for ImageClip compatibility
        if arr.shape[2] == 4:
            arr = arr[:, :, :3]
        return arr

    def _render_channel_loop(self, thumb_path: str, title: str, *, kind: str = "past") -> "np.ndarray":
        """Mini 'watch next' card with the channel's top video.

        Renders a horizontal pill in the upper third (between hook zone and
        subtitle pill) with a small thumbnail + title. Keeps viewers inside
        the channel ecosystem during the swipe-decision window.

        `kind` controls the label so we don't pretend an *upcoming* topic is
        a clickable existing video:
          - "past"      -> "СМОТРИ СЛЕДУЮЩИМ" (legacy behaviour)
          - "upcoming"  -> "СКОРО НА КАНАЛЕ"  (teaser for queued/series topic)
        """
        from PIL import ImageFont as _IF
        img = Image.new("RGBA", (self.WIDTH, self.HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        # Layout: thumbnail on left, label + title on right, capsule background.
        card_w = self.WIDTH - 120
        card_h = 220
        card_x = (self.WIDTH - card_w) // 2
        card_y = int(self.HEIGHT * 0.22)   # upper third
        r = 28
        try:
            draw.rounded_rectangle(
                [card_x, card_y, card_x + card_w, card_y + card_h],
                radius=r, fill=(8, 10, 24, 220),
                outline=(255, 232, 0, 255), width=4,
            )
        except AttributeError:
            draw.rectangle([card_x, card_y, card_x + card_w, card_y + card_h],
                           fill=(8, 10, 24, 220))

        # Thumbnail (kept 16:9, downscaled).
        pad = 16
        tw = 280
        th = int(tw * 9 / 16)  # 157
        tx = card_x + pad
        ty = card_y + (card_h - th) // 2
        try:
            thumb = Image.open(thumb_path).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)
            # Rounded corners mask.
            mask = Image.new("L", (tw, th), 0)
            try:
                ImageDraw.Draw(mask).rounded_rectangle([0, 0, tw, th], radius=14, fill=255)
            except AttributeError:
                ImageDraw.Draw(mask).rectangle([0, 0, tw, th], fill=255)
            img.paste(thumb, (tx, ty), mask)
        except Exception:
            # Fallback: yellow placeholder block.
            try:
                draw.rounded_rectangle([tx, ty, tx + tw, ty + th], radius=14, fill=(255, 232, 0, 255))
            except AttributeError:
                draw.rectangle([tx, ty, tx + tw, ty + th], fill=(255, 232, 0, 255))

        # Play triangle overlay on thumbnail.
        cx_t = tx + tw // 2
        cy_t = ty + th // 2
        tri_size = 36
        draw.polygon(
            [(cx_t - tri_size // 2, cy_t - tri_size),
             (cx_t - tri_size // 2, cy_t + tri_size),
             (cx_t + tri_size, cy_t)],
            fill=(255, 255, 255, 240),
        )

        # Text area.
        text_x = tx + tw + 22
        text_w = (card_x + card_w - pad) - text_x

        try:
            lf = _IF.truetype("arialbd.ttf", 30)
        except OSError:
            lf = _IF.load_default()
        # Use language-aware labels and distinguish upcoming vs past.
        lang = (getattr(settings, "CONTENT_LANGUAGE", "ru") or "ru").lower()
        if kind == "upcoming":
            label = "СКОРО НА КАНАЛЕ" if lang.startswith("ru") else "COMING NEXT"
        else:
            label = "СМОТРИ СЛЕДУЮЩИМ" if lang.startswith("ru") else "WATCH NEXT"
        draw.text((text_x, card_y + 22), label, font=lf, fill=(255, 232, 0, 255))

        # Title (2 lines max, shrink-to-fit).
        title = self._strip_emoji((title or "").strip())[:80]
        size = 38
        font = None
        while size >= 22:
            try:
                font = _IF.truetype("arialbd.ttf", size)
            except OSError:
                font = _IF.load_default()
                break
            lines = self._wrap_lines(title, font, text_w)
            if len(lines) <= 2:
                break
            size -= 4
        lines = self._wrap_lines(title, font, text_w)[:2]
        y = card_y + 22 + 38
        for line in lines:
            for dx in (-1, 1):
                for dy in (-1, 1):
                    draw.text((text_x + dx, y + dy), line, font=font, fill=(0, 0, 0, 255))
            draw.text((text_x, y), line, font=font, fill=(255, 255, 255, 255))
            y += size + 6
            
        arr = np.array(img)
        # Convert RGBA to RGB for ImageClip compatibility
        if arr.shape[2] == 4:
            arr = arr[:, :, :3]
        return arr

    def _build_emoji_clips(self, words: list, duration: float, ImageClip):
        """Brief emoji bursts on selected words; subtle pop+fade."""
        try:
            from core.emoji_burst import pick_emojis
        except Exception:
            return []
        mapping = pick_emojis(words)
        if not mapping:
            return []

        clips = []
        for idx, emoji in mapping.items():
            if idx >= len(words):
                continue
            w = words[idx]
            t0 = max(0.0, float(w.get("start", 0.0)))
            if t0 >= duration:
                continue
            d = 0.85  # short pop
            d = min(d, max(0.2, duration - t0))
            frame = self._render_emoji(emoji, size=240)
            ic = ImageClip(frame).set_start(t0).set_duration(d)
            try:
                ic = ic.crossfadein(0.08).crossfadeout(0.18)
            except Exception:
                pass
            clips.append(ic)
        logger.info(f"Emoji bursts: {len(clips)} placed")
        return clips

    def compose(
        self,
        audio_path: str,
        script: str,
        video_id: int,
        backgrounds=None,
        words=None,
        scene_durations=None,
        outro_text: str = "",
        hook_style: str = "",
        format_type: str = "",
        outro_label: str = "",
        outro_cta: str = "",
        channel_loop: dict | None = None,
    ) -> str:
        # Stash outro text for inner block to use without changing many signatures.
        self._outro_text = outro_text or ""
        self._outro_label = outro_label or ""
        self._outro_cta = outro_cta or ""
        self._channel_loop = channel_loop or None
        self._hook_style = hook_style or ""
        self._format_type = format_type or ""
        # Per-render observability: collect a structured summary of what
        # happened in this compose() so the operator can answer post-mortem
        # questions ("why no music on video N") without grep-ing logs.
        from core.render_report import ReportBuilder
        self._report = ReportBuilder(video_id=video_id)
        self._report.update(
            hook_style=self._hook_style,
            format_type=self._format_type,
            scene_count=len(backgrounds) if isinstance(backgrounds, list) else 0,
        )
        from moviepy.editor import (
            AudioFileClip,
            CompositeAudioClip,
            ImageClip as _OriginalImageClip,
            ColorClip,
            CompositeVideoClip,
            concatenate_videoclips,
        )
        import moviepy.audio.fx.all as afx
        import random as _rnd

        def SafeImageClip(frame, *args, **kwargs):
            if isinstance(frame, str):
                try:
                    from PIL import Image
                    with Image.open(frame) as img:
                        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                            frame = np.array(img.convert('RGBA'))
                        else:
                            frame = np.array(img.convert('RGB'))
                except Exception:
                    return _OriginalImageClip(frame, *args, **kwargs)

            if isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 4:
                rgb = frame[:, :, :3]
                alpha = frame[:, :, 3] / 255.0
                kwargs.pop("transparent", None)
                kwargs.pop("ismask", None)
                clip = _OriginalImageClip(rgb, *args, **kwargs)
                clip = clip.set_mask(_OriginalImageClip(alpha, ismask=True))
                return clip
            if isinstance(frame, np.ndarray):
                kwargs.pop("transparent", None)
            return _OriginalImageClip(frame, *args, **kwargs)

        ImageClip = SafeImageClip

        # Backward compat: accept str or list
        if isinstance(backgrounds, str):
            backgrounds = [backgrounds]
        backgrounds = [b for b in (backgrounds or []) if b and Path(b).exists()]

        out_path = self.output_dir / f"video_{video_id}.mp4"
        # Reset prebake-side karaoke flag so a previous compose call's
        # state can't leak into the new one when self is reused.
        self._karaoke_burned_via_ass = False
        logger.info(f"Video: composing video {video_id} (scenes={len(backgrounds)})")

        voice = AudioFileClip(audio_path)
        duration = voice.duration

        # --- Outro layout (computed early) -----------------------
        # Decide where the staggered end-of-video overlays will live
        # BEFORE we start building sub_clips. Word-burst, number
        # callout and other in-script overlays need this so they can
        # filter out timestamps that would visibly clash with the
        # outro card / replay_bait / next_video_teaser. Previously
        # the layout was computed in the outro_card section AFTER
        # those overlays were already placed → skip windows always
        # fell back to the legacy "last 1.5s" assumption and the
        # staggered guard never actually fired.
        try:
            from core.outro_layout import compute as _outro_compute
            self._outro_layout = _outro_compute(
                duration_s=float(duration),
                outro_dur=1.5,
                teaser_dur=float(getattr(
                    settings, "NEXT_VIDEO_TEASER_DURATION_S", 1.6,
                )),
                replay_dur=float(getattr(
                    settings, "REPLAY_BAIT_DURATION_S", 1.0,
                )),
                loop_dur=min(2.5, float(duration) * 0.25),
                outro_card_enabled=True,
                teaser_enabled=bool(getattr(
                    settings, "NEXT_VIDEO_TEASER_ENABLED", True,
                )),
                replay_enabled=bool(getattr(
                    settings, "REPLAY_BAIT_ENABLED", True,
                )),
                loop_enabled=bool(getattr(
                    settings, "CHANNEL_LOOP_ENABLED", True,
                )),
            )
        except Exception as _e:
            logger.debug(f"outro_layout precompute skipped ({_e})")
            self._outro_layout = None

        # Mix in random background music if any.
        #
        # SFX-vs-music defence: a real music track for a 30-60s short is
        # at least ~500 KB (≈30s of mp3). Anything smaller in this folder
        # is invariably a sound-effect file (whoosh, ding, sting, riser)
        # that someone accidentally dropped into ``assets/music/``.
        # Picking such a file gave videos 101 & 102 a 2-second "whoosh"
        # as background music. Drop them at selection time so this can't
        # recur even if SFX get mis-filed again.
        music_dir = settings.PROJECT_ROOT / "assets" / "music"
        music_files = []
        if music_dir.exists():
            min_music_bytes = int(getattr(settings, "MUSIC_MIN_FILE_BYTES", 500_000))
            for f in music_dir.iterdir():
                if f.suffix.lower() not in (".mp3", ".wav", ".m4a", ".ogg"):
                    continue
                try:
                    if f.stat().st_size < min_music_bytes:
                        logger.debug(
                            f"music: skipping {f.name} "
                            f"({f.stat().st_size}B < {min_music_bytes}B; "
                            f"likely SFX, not music)"
                        )
                        continue
                except OSError:
                    continue
                music_files.append(f)
        audio_layers = [voice]
        mpath = None  # set inside `if music_files`; consumed by beat_sync below
        self._report.update(
            music_pool_size=len(music_files),
            music_track=None,
            music_ducking_attempted=False,
            music_ducking_ok=False,
            music_mix_mode="none",
        )
        if music_files:
            try:
                from core.music_mood import pick_music
                mpath = pick_music(music_files, self._hook_style, self._format_type) or _rnd.choice(music_files)
            except Exception as e:
                logger.warning(f"Music mood pick failed ({e}); random")
                mpath = _rnd.choice(music_files)
            # Record which track was used for this video so the weekly
            # retention learner can correlate music_track -> avg_view_pct.
            try:
                from core.music_perf import record_track
                record_track(video_id, mpath.name)
            except Exception as e:
                logger.debug(f"music_perf record failed: {e}")
            try:
                # Sidechain-duck music under the voiceover. Produces a ducked
                # WAV we can mix in directly; when ducking is unavailable we
                # fall back to a flat volume pass (the previous behaviour).
                ducked_path = None
                self._report.set("music_track", mpath.name)
                if getattr(settings, "MUSIC_SIDECHAIN_DUCK_ENABLED", True):
                    self._report.set("music_ducking_attempted", True)
                    try:
                        from core.audio_duck import duck_music
                        tmp = settings.PROJECT_ROOT / "output" / "audio" / f"video_{video_id}_music.wav"
                        ducked_path = duck_music(
                            str(mpath), audio_path, str(tmp),
                            music_volume=float(getattr(
                                settings, "MUSIC_DUCK_BASE_VOLUME", 0.30
                            )),
                        )
                    except Exception as e:
                        logger.warning(f"Music sidechain-duck failed ({e})")
                        self._report.set("music_ducking_error", str(e)[:200])

                if ducked_path:
                    music = AudioFileClip(ducked_path)
                    # Guard: ducked output must cover ~the full voice duration.
                    # If ffmpeg sidechain produced a truncated file (rare, but
                    # observed with malformed input or quota interruption), we
                    # fall through to the flat-volume path instead of mixing
                    # in 2 seconds of music over a 40-second video.
                    voice_dur = float(getattr(voice, "duration", 0.0) or 0.0)
                    min_required = max(voice_dur, duration) * 0.95
                    if music.duration < min_required:
                        logger.warning(
                            f"Music: ducked output too short "
                            f"({music.duration:.2f}s < {min_required:.2f}s); "
                            f"falling back to flat-volume mix"
                        )
                        try:
                            music.close()
                        except Exception:
                            pass
                        ducked_path = None
                if ducked_path:
                    if music.duration < duration:
                        music = music.fx(afx.audio_loop, duration=duration)
                    else:
                        music = music.subclip(0, duration)
                    music = music.audio_fadeout(1.0)
                    audio_layers.append(music)
                    self._report.update(music_ducking_ok=True, music_mix_mode="ducked")
                    logger.info(f"Music: mixed '{mpath.name}' (sidechain-ducked)")
                else:
                    music = AudioFileClip(str(mpath))
                    if music.duration < duration:
                        music = music.fx(afx.audio_loop, duration=duration)
                    else:
                        music = music.subclip(0, duration)
                    music = music.fx(afx.volumex, self.MUSIC_VOLUME).audio_fadeout(1.0)
                    audio_layers.append(music)
                    self._report.set("music_mix_mode", "flat")
                    logger.info(f"Music: mixed '{mpath.name}' at flat vol={self.MUSIC_VOLUME}")
            except Exception as e:
                logger.warning(f"Music mix failed ({e})")
                self._report.set("music_mix_error", str(e)[:200])

        # SFX on words containing digits (whoosh/ding from assets/sfx/)
        sfx_dir = settings.PROJECT_ROOT / "assets" / "sfx"
        sfx_files = []
        if sfx_dir.exists():
            sfx_files = [f for f in sfx_dir.iterdir()
                         if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
        if sfx_files and words:
            try:
                placed = 0
                for w in words:
                    if not re.search(r"\d", w.get("word", "")):
                        continue
                    start = float(w.get("start", 0))
                    if start >= duration:
                        continue
                    sfx = AudioFileClip(str(_rnd.choice(sfx_files)))
                    sfx = sfx.fx(afx.volumex, self.SFX_VOLUME).set_start(start)
                    audio_layers.append(sfx)
                    placed += 1
                logger.info(f"SFX: placed {placed} on numeric words")
                self._report.set("sfx_numeric_count", placed)
            except Exception as e:
                logger.warning(f"SFX overlay failed ({e})")
                self._report.set("sfx_numeric_error", str(e)[:200])

        # Cut SFX — short whoosh/pop on every scene boundary. Numeric
        # word SFX above fires only on digits; this fills the gap at
        # every visual transition (where it matters most for perceived
        # pacing). Boundaries derived from the same scene durations the
        # bg-concat block uses below, so audio + video cuts stay aligned.
        if (sfx_files and backgrounds
                and getattr(settings, "CUT_SFX_ENABLED", True)):
            try:
                if scene_durations and len(scene_durations) == len(backgrounds):
                    _raw = [max(1.0, float(d)) for d in scene_durations]
                    _scale = duration / sum(_raw) if sum(_raw) > 0 else 1.0
                    _durs = [d * _scale for d in _raw]
                else:
                    _durs = [duration / max(1, len(backgrounds))] * len(backgrounds)
                from core.cut_sfx import (
                    boundaries_from_durations as _bnd,
                    place_at_boundaries as _place,
                )
                cuts = _place(
                    _bnd(_durs),
                    sfx_files,
                    AudioFileClip=AudioFileClip,
                    afx=afx,
                    volume=float(getattr(settings, "CUT_SFX_VOLUME", 0.30)),
                    rng=_rnd,
                    min_gap_s=float(getattr(settings, "CUT_SFX_MIN_GAP_S", 0.6)),
                )
                audio_layers.extend(cuts)
                self._report.set("sfx_cut_count", len(cuts))
            except Exception as e:
                logger.warning(f"cut_sfx integration failed ({e})")
                self._report.set("sfx_cut_error", str(e)[:200])

        # Intro SFX (impact / bass-drop) at t=0 to punctuate the hook.
        intro_dir = settings.PROJECT_ROOT / "assets" / "intro"
        intro_files = []
        if intro_dir.exists():
            intro_files = [f for f in intro_dir.iterdir()
                           if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
        # Fallback: reuse a regular SFX as intro if no dedicated file.
        if not intro_files and sfx_files:
            intro_files = sfx_files
        if intro_files:
            try:
                ipath = _rnd.choice(intro_files)
                intro = AudioFileClip(str(ipath)).fx(afx.volumex, self.INTRO_SFX_VOLUME)
                intro = intro.subclip(0, min(intro.duration, 1.2)).set_start(0)
                audio_layers.append(intro)
                logger.info(f"Intro SFX: '{ipath.name}' at vol={self.INTRO_SFX_VOLUME}")
            except Exception as e:
                logger.warning(f"Intro SFX failed ({e})")

        # Overlay-triggered SFX — звуки синхронизированные с визуальными событиями.
        # Добавляем pop на дудлы, клавиатурный tap на text_reveal,
        # glitch/whoosh на pattern_interrupt. Работает только если есть SFX-файлы.
        if getattr(settings, "OVERLAY_SFX_ENABLED", True):
            try:
                from core.sfx_overlay import build_sfx_audio_clips as _sfx_overlay
                _overlay_clips = _sfx_overlay(
                    script=script or "",
                    words=words,
                    duration_s=float(duration),
                    sfx_dir=sfx_dir,
                    AudioFileClip=AudioFileClip,
                    afx=afx,
                    rng=_rnd,
                )
                if _overlay_clips:
                    audio_layers.extend(_overlay_clips)
                    self._report.set("sfx_overlay_count", len(_overlay_clips))
            except Exception as e:
                logger.warning(f"Overlay SFX failed ({e})")

        audio = CompositeAudioClip(audio_layers) if len(audio_layers) > 1 else voice

        # --- Background: concatenate scene clips ---
        if backgrounds:
            try:
                # Per-scene durations: explicit if provided, else equal split.
                if scene_durations and len(scene_durations) == len(backgrounds):
                    durs = [max(1.0, float(d)) for d in scene_durations]
                    scale = duration / sum(durs)
                    durs = [d * scale for d in durs]
                    logger.info(
                        "Video: bg = "
                        + ", ".join(f"{d:.1f}s" for d in durs)
                        + " (semantic)"
                    )
                else:
                    scene_dur = duration / len(backgrounds)
                    durs = [scene_dur] * len(backgrounds)
                    logger.info(f"Video: bg = {len(backgrounds)} scenes x {scene_dur:.1f}s")

                # Beat-sync — snap boundaries to the picked music track's
                # beats. Adds visual "pulse" matching audio rhythm. Falls
                # back silently if librosa is missing or no music track.
                if (getattr(settings, "BEAT_SYNC_ENABLED", True)
                        and mpath is not None and len(durs) >= 2):
                    try:
                        from core.beat_sync import (
                            detect_beats as _bs_detect,
                            snap_durations as _bs_snap,
                        )
                        _beats = _bs_detect(mpath)
                        # Cache beats for downstream overlays (impact_frame
                        # flashes on beat-aligned scene cuts).
                        self._beat_times_cache = list(_beats) if _beats else None
                        if _beats:
                            new_durs = _bs_snap(
                                durs, _beats,
                                total=duration,
                                max_shift_s=float(getattr(
                                    settings, "BEAT_SYNC_MAX_SHIFT_S", 0.4)),
                                min_scene_s=float(getattr(
                                    settings, "BEAT_SYNC_MIN_SCENE_S", 1.5)),
                            )
                            logger.info(
                                "beat_sync: " +
                                ", ".join(f"{d:.2f}s" for d in new_durs)
                            )
                            durs = new_durs
                    except Exception as e:
                        logger.debug(f"beat_sync skipped ({e})")

                # Cut-velocity boost: viral Shorts cut every 1-2s in the
                # opening. If the first scene is longer than CUT_VELOCITY_FIRST_S,
                # clamp it and donate the excess time to the next scene.
                # This creates an early visual cut at the exact moment
                # (~1.5-2s) when scroll-away peaks.
                cv_first = float(getattr(settings, "CUT_VELOCITY_FIRST_S", 1.8))
                if len(durs) >= 2 and durs[0] > cv_first + 0.4:
                    excess = durs[0] - cv_first
                    durs[0] = cv_first
                    durs[1] += excess
                    logger.info(
                        f"Video: cut-velocity — first scene clamped to {cv_first:.1f}s "
                        f"(donated {excess:.1f}s to scene 2)"
                    )
                # PATH A — pre-bake bg via single ffmpeg filtergraph.
                # When enabled AND the picked transition is "cut" (the
                # only kind ffmpeg-side here), we collapse rapid_cut +
                # ken_burns + color_grade + concat into ONE ffmpeg pass
                # and load the result as a single VideoFileClip. moviepy
                # then reads bg sequentially with no per-frame Python.
                # Falls back transparently to the legacy moviepy path on
                # any error or when conditions aren't met.
                prebake_ok = False
                transition_id = "cut"
                if (getattr(settings, "BG_PREBAKE_ENABLED", False)
                        and len(backgrounds) >= 1):
                    try:
                        # Transition selection. Prebake only knows hard
                        # "cut", so by default we force `cut` whenever
                        # BG_PREBAKE_ENABLED is on (the latency win
                        # outweighs transition variety). Users who want
                        # the transitions bandit back can flip
                        # ``BG_PREBAKE_FORCE_CUT=False`` and accept the
                        # ~80% chance prebake gets skipped.
                        force_cut = bool(getattr(
                            settings, "BG_PREBAKE_FORCE_CUT", True,
                        ))
                        if force_cut:
                            transition_id = "cut"
                            try:
                                from core.transitions import (
                                    record_choice as _tr_record,
                                )
                                _tr_record(video_id, "cut")
                            except Exception:
                                pass
                        elif (getattr(settings, "SCENE_TRANSITIONS_ENABLED", True)
                                and len(backgrounds) >= 2):
                            from core.transitions import (
                                pick_transition,
                                record_choice as _tr_record,
                            )
                            transition_id = pick_transition(
                                epsilon=float(getattr(
                                    settings, "SCENE_TRANSITION_EPSILON", 0.25,
                                )),
                            )
                            try:
                                _tr_record(video_id, transition_id)
                            except Exception:
                                pass
                        if transition_id != "cut":
                            raise RuntimeError(
                                f"prebake skipped: transition={transition_id}"
                            )

                        # Pick ken_burns kind (so bandit weights still update).
                        kb_kind = None
                        if getattr(settings, "KEN_BURNS_ENABLED", True):
                            from core.ken_burns import (
                                pick_motion as _kb_pick,
                                record_choice as _kb_record,
                            )
                            kb_kind = _kb_pick(epsilon=float(getattr(
                                settings, "KEN_BURNS_EPSILON", 0.30,
                            )))
                            try:
                                _kb_record(video_id, kb_kind)
                            except Exception:
                                pass

                        # Pick palette — same heuristic as the legacy path.
                        palette_pre = None
                        palette_id = "neutral"
                        if getattr(settings, "COLOR_GRADE_ENABLED", True):
                            topic_str = ""
                            try:
                                from core.db import db as _db
                                from core.models import Video as _V
                                with _db.get_session() as _s:
                                    _v = _s.query(_V).filter_by(id=video_id).first()
                                    topic_str = (_v.topic if _v else "") or ""
                            except Exception as e:
                                logger.debug(
                                    f"color_grade: topic lookup failed ({e})"
                                )
                            from core.color_grade import palette_for
                            palette_id, palette_dict = palette_for(topic=topic_str)
                            if palette_id != "neutral":
                                palette_pre = palette_dict

                        # Build per-scene rapid_cut plans (offsets+durs).
                        from core.rapid_cut import plan_offsets as _rc_plan
                        rc_target = float(getattr(
                            settings, "RAPID_CUT_TARGET_S", 1.5,
                        ))
                        scene_plans = []
                        for p, d in zip(backgrounds, durs):
                            if getattr(settings, "RAPID_CUT_ENABLED", True):
                                scene_plans.append(_rc_plan(
                                    p, total_duration=d,
                                    target_cut_s=rc_target, rng=_rnd,
                                ))
                            else:
                                scene_plans.append([(0.0, d)])

                        # Optional: bake karaoke captions directly into
                        # the prebake via libass. Drops the heaviest
                        # moviepy layer (per-word ImageClip stack) without
                        # adding a second encode pass — it's just one
                        # more filter node. Toggle via KARAOKE_VIA_ASS.
                        ass_path: Path | None = None
                        karaoke_burned = False
                        if (getattr(settings, "KARAOKE_VIA_ASS", False)
                                and words):
                            try:
                                from core.karaoke_ass import write_ass as _kw_ass
                                ass_path = _kw_ass(
                                    words,
                                    self.output_dir / f"_karaoke_{video_id}.ass",
                                    width=self.WIDTH, height=self.HEIGHT,
                                    bottom_px=self.SUBTITLE_BOTTOM_OFFSET,
                                )
                            except Exception as e:
                                logger.warning(
                                    f"karaoke_ass: build failed ({e}); "
                                    f"karaoke will fall back to moviepy"
                                )
                                ass_path = None

                        from core.bg_prebake import prebake as _prebake
                        prebake_path = self.output_dir / f"_bg_prebake_{video_id}.mp4"
                        with _step_timer(
                            "compose.prebake_bg", video_id=video_id,
                            n_scenes=len(backgrounds),
                            ken_burns=kb_kind or "none",
                            palette=palette_id,
                            ass=bool(ass_path),
                        ):
                            result = _prebake(
                                scene_sources=backgrounds,
                                scene_plans=scene_plans,
                                ken_burns_kind=kb_kind,
                                palette=palette_pre,
                                out_path=prebake_path,
                                ass_subs=ass_path,
                            )
                        if result is not None:
                            from moviepy.editor import VideoFileClip as _VFC2
                            bg = _VFC2(str(result)).without_audio()
                            prebake_ok = True
                            karaoke_burned = bool(ass_path)
                            logger.info(
                                f"BG pre-baked via ffmpeg: scenes={len(backgrounds)} "
                                f"ken_burns={kb_kind or 'none'} palette={palette_id} "
                                f"transition={transition_id} "
                                f"karaoke={'ASS' if karaoke_burned else 'moviepy'} "
                                f"-> {prebake_path.name}"
                            )
                            # Stash the flag on self so the karaoke
                            # branch below can see it without threading
                            # another local through the long compose
                            # function.
                            self._karaoke_burned_via_ass = karaoke_burned
                    except Exception as e:
                        logger.warning(
                            f"bg_prebake path skipped ({e}); falling back to moviepy"
                        )
                        prebake_ok = False

                # DA — rapid-cut pacing: subdivide each scene into 1.5s
                # micro-cuts using different offsets of the same source.
                # Stacks with cut-velocity boost above (which only clamped
                # the FIRST scene). Falls back to single-load on any error.
                if not prebake_ok and getattr(settings, "RAPID_CUT_ENABLED", True):
                    try:
                        from moviepy.editor import VideoFileClip as _VFC
                        from core.rapid_cut import build_scene_clip as _rc
                        target_cut = float(getattr(
                            settings, "RAPID_CUT_TARGET_S", 1.5
                        ))

                        def _load_subclip(path, start, dur):
                            sub = _VFC(path).subclip(
                                start, start + max(0.5, dur),
                            )
                            return self._load_clip_from(sub, dur, punch=False)

                        scene_clips = []
                        for i, (p, d) in enumerate(zip(backgrounds, durs)):
                            try:
                                clip = _rc(
                                    p, total_duration=d,
                                    load_subclip=_load_subclip,
                                    concatenate_videoclips=concatenate_videoclips,
                                    target_cut_s=target_cut,
                                )
                                scene_clips.append(clip)
                            except Exception as e:
                                logger.debug(
                                    f"rapid_cut scene {i} fallback ({e})"
                                )
                                scene_clips.append(self._load_clip(p, d))
                    except Exception as e:
                        logger.warning(f"rapid_cut disabled: {e}")
                        scene_clips = [self._load_clip(p, d) for p, d in zip(backgrounds, durs)]
                elif not prebake_ok:
                    scene_clips = [self._load_clip(p, d) for p, d in zip(backgrounds, durs)]
                else:
                    scene_clips = []  # bg already built by prebake

                # AG — Ken Burns: per-scene zoom+pan picked by bandit. Same
                # motion kind for the whole video so the visual feels coherent.
                if (not prebake_ok
                        and getattr(settings, "KEN_BURNS_ENABLED", True)
                        and scene_clips):
                    try:
                        from core.ken_burns import (
                            pick_motion as _kb_pick,
                            apply_motion as _kb_apply,
                            record_choice as _kb_record,
                        )
                        kb_kind = _kb_pick(epsilon=float(getattr(
                            settings, "KEN_BURNS_EPSILON", 0.30
                        )))
                        try:
                            _kb_record(video_id, kb_kind)
                        except Exception:
                            pass
                        scene_clips = [_kb_apply(c, kind=kb_kind) for c in scene_clips]
                        logger.info(f"Ken Burns motion: {kb_kind}")
                    except Exception as e:
                        logger.warning(f"Ken Burns skipped ({e})")

                # AE — pick a single transition style per video and apply it
                # at every scene boundary. Bandit-driven; falls back to plain
                # concatenate when disabled or on any error.
                if (not prebake_ok
                        and getattr(settings, "SCENE_TRANSITIONS_ENABLED", True)
                        and len(scene_clips) >= 2):
                    try:
                        from core.transitions import (
                            pick_transition,
                            assemble_with_transitions,
                            record_choice as _tr_record,
                        )
                        transition_id = pick_transition(
                            epsilon=float(getattr(
                                settings, "SCENE_TRANSITION_EPSILON", 0.25
                            )),
                        )
                        try:
                            _tr_record(video_id, transition_id)
                        except Exception:
                            pass
                        bg_candidate = assemble_with_transitions(
                            scene_clips,
                            kind=transition_id,
                            dur=float(getattr(
                                settings, "SCENE_TRANSITION_DURATION_S", 0.20
                            )),
                            concatenate_videoclips=concatenate_videoclips,
                        )
                        if bg_candidate is not None:
                            bg = bg_candidate
                            logger.info(f"Scene transition: {transition_id}")
                        else:
                            bg = concatenate_videoclips(scene_clips, method="compose")
                    except Exception as e:
                        logger.warning(f"Scene transitions failed ({e}); plain concat")
                        bg = concatenate_videoclips(scene_clips, method="compose")
                elif not prebake_ok:
                    bg = concatenate_videoclips(scene_clips, method="compose")

                # AD — per-topic / per-series colour grading on the whole
                # B-roll stream. Pure-numpy LUT applied via fl_image. Same
                # series_id always renders with the same palette so viewers
                # learn the visual identity.
                if not prebake_ok and getattr(settings, "COLOR_GRADE_ENABLED", True):
                    try:
                        topic_str = ""
                        try:
                            from core.db import db as _db
                            from core.models import Video as _V
                            with _db.get_session() as _s:
                                _v = _s.query(_V).filter_by(id=video_id).first()
                                topic_str = (_v.topic if _v else "") or ""
                        except Exception as e:
                            logger.debug(f"color_grade: topic lookup failed ({e})")
                        from core.color_grade import palette_for, make_grader
                        palette_id, palette = palette_for(topic=topic_str)
                        if palette_id != "neutral":
                            bg = bg.fl_image(make_grader(palette))
                            logger.info(f"Color grade: palette={palette_id}")
                    except Exception as e:
                        logger.warning(f"Color grade skipped ({e})")
            except Exception as e:
                logger.warning(f"Multi-scene bg failed ({e}); using solid color")
                bg = ColorClip(size=(self.WIDTH, self.HEIGHT), color=self.BG_COLOR, duration=duration)
        else:
            bg = ColorClip(size=(self.WIDTH, self.HEIGHT), color=self.BG_COLOR, duration=duration)

        # --- Subtitles: karaoke if word timings present, else chunked ---
        if words:
            # When karaoke was burned into the prebake via ASS (libass
            # in ffmpeg), skip the moviepy karaoke layer entirely. Other
            # caption-adjacent overlays (doodle, callouts) still attach.
            if getattr(self, "_karaoke_burned_via_ass", False):
                logger.info("Karaoke: rendered via ASS in bg_prebake (skipped moviepy layer)")
                sub_clips = []
            else:
                sub_clips = self._build_karaoke_clips(words, duration, ImageClip)
            # Emoji bursts layered on top of karaoke for selected wow-words.
            # Disabled by default: PIL+seguiemj on Windows often renders color emoji
            # as □ squares. Set EMOJI_BURST_ENABLED=1 in .env to re-enable.
            if getattr(settings, "EMOJI_BURST_ENABLED", False):
                try:
                    emoji_clips = self._build_emoji_clips(words, duration, ImageClip)
                    sub_clips = list(sub_clips) + list(emoji_clips)
                except Exception as e:
                    logger.warning(f"Emoji bursts skipped ({e})")

            # Compute hook + outro skip windows ONCE so both
            # number_callout and word_burst can reuse the same set —
            # eliminates wasted work on overlays that would visibly
            # collide with the hook card or staggered end-of-video
            # slots.
            _overlay_skip: list[tuple[float, float]] = []
            try:
                _hook_dur = min(self.HOOK_DURATION, duration * 0.4)
                if _hook_dur > 0:
                    _overlay_skip.append((0.0, float(_hook_dur)))
                _layout = getattr(self, "_outro_layout", None)
                if _layout is not None and _layout.staggered:
                    for _slot in (
                        _layout.next_video_teaser,
                        _layout.outro_card,
                        _layout.replay_bait,
                    ):
                        if _slot is not None:
                            _overlay_skip.append(
                                (float(_slot.start), float(_slot.end))
                            )
                else:
                    _overlay_skip.append(
                        (max(0.0, duration - 1.5), float(duration))
                    )
            except Exception as _e:
                logger.debug(f"overlay skip-windows calc failed ({_e})")

            # AK — Stat card (runs BEFORE number_callout so we can suppress
            # the same digit being callout-popped at the same instant).
            # Picks at most ONE headliner number and reveals it as a big
            # centred card with the value ticking 0 → target.
            if getattr(settings, "STAT_CARD_ENABLED", True):
                try:
                    from core.stat_card import build_overlays as _sc
                    _sc_clips, _sc_occupied = _sc(
                        ImageClip=ImageClip,
                        words=words,
                        script=script or "",
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        tick_dur_s=float(getattr(
                            settings, "STAT_CARD_TICK_DUR_S", 0.40,
                        )),
                        hold_dur_s=float(getattr(
                            settings, "STAT_CARD_HOLD_DUR_S", 1.00,
                        )),
                        fade_dur_s=float(getattr(
                            settings, "STAT_CARD_FADE_DUR_S", 0.20,
                        )),
                        skip_windows=_overlay_skip,
                    )
                    sub_clips = list(sub_clips) + list(_sc_clips)
                    # Reserve the stat-card's window so number_callout
                    # doesn't double-pop the same digit.
                    _overlay_skip.extend(_sc_occupied)
                except Exception as e:
                    logger.warning(f"Stat card skipped ({e})")

            # AC — Animated number callouts: punch up percentages / years /
            # currency moments with a bouncing-text overlay synced to TTS.
            _number_callout_active = bool(
                getattr(settings, "NUMBER_CALLOUT_ENABLED", True)
            )
            if _number_callout_active:
                try:
                    from core.number_callout import build_overlays as _nc
                    sub_clips = list(sub_clips) + list(_nc(
                        ImageClip=ImageClip,
                        script=script or "",
                        words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        callout_dur_s=float(getattr(
                            settings, "NUMBER_CALLOUT_DURATION_S", 0.6
                        )),
                        skip_windows=_overlay_skip,
                    ))
                except Exception as e:
                    logger.warning(f"Number callout skipped ({e})")

            # AH — Doodle annotations on attention-cue phrases.
            if getattr(settings, "DOODLE_ENABLED", True):
                try:
                    from core.doodle import build_overlays as _doodle
                    sub_clips = list(sub_clips) + list(_doodle(
                        ImageClip=ImageClip,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        script=script or "", words=words,
                    ))
                except Exception as e:
                    logger.warning(f"Doodle overlays skipped ({e})")

            # AL — Lower-third nameplate. Runs BEFORE image_cutaway so we
            # can tell the cutaway layer which icon is already booked
            # for the lower-third (otherwise the same brand would also
            # fire as a right-edge badge, doubling up visually).
            _nameplate_excluded: set[str] = set()
            if getattr(settings, "NAMEPLATE_ENABLED", True):
                try:
                    from core.nameplate import build_overlays as _np
                    _np_clips, _nameplate_excluded = _np(
                        ImageClip=ImageClip,
                        words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        hold_dur_s=float(getattr(
                            settings, "NAMEPLATE_HOLD_DUR_S", 1.6,
                        )),
                        fade_in_s=float(getattr(
                            settings, "NAMEPLATE_FADE_IN_S", 0.20,
                        )),
                        fade_out_s=float(getattr(
                            settings, "NAMEPLATE_FADE_OUT_S", 0.25,
                        )),
                        skip_windows=_overlay_skip,
                    )
                    sub_clips = list(sub_clips) + list(_np_clips)
                except Exception as e:
                    logger.warning(f"Nameplate skipped ({e})")

            # AI — Image cutaway: pop a small icon card on the side of the
            # screen when the narrator says a known keyword (Python, GitHub,
            # Docker…). Re-uses ``_overlay_skip`` so the card never lands on
            # top of the hook or the staggered outro stack. ``exclude_icons``
            # comes from the nameplate layer above so the same brand doesn't
            # appear twice in different visual styles.
            if getattr(settings, "IMAGE_CUTAWAY_ENABLED", True):
                try:
                    from core.image_cutaway import build_overlays as _ic
                    sub_clips = list(sub_clips) + list(_ic(
                        ImageClip=ImageClip,
                        words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        cutaway_dur_s=float(getattr(
                            settings, "IMAGE_CUTAWAY_DURATION_S", 0.7,
                        )),
                        max_per_video=int(getattr(
                            settings, "IMAGE_CUTAWAY_MAX_PER_VIDEO", 4,
                        )),
                        min_gap_s=float(getattr(
                            settings, "IMAGE_CUTAWAY_MIN_GAP_S", 3.0,
                        )),
                        skip_windows=_overlay_skip,
                        exclude_icons=_nameplate_excluded,
                    ))
                except Exception as e:
                    logger.warning(f"Image cutaway skipped ({e})")

            # AM — Question-mark sting: pop a stylised '?' on the last
            # word of every '?'-sentence. Universal beat reinforcement.
            if getattr(settings, "QUESTION_STING_ENABLED", True):
                try:
                    from core.question_sting import build_overlays as _qs
                    sub_clips = list(sub_clips) + list(_qs(
                        ImageClip=ImageClip,
                        script=script or "",
                        words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        sting_dur_s=float(getattr(
                            settings, "QUESTION_STING_DURATION_S", 0.55,
                        )),
                        max_per_video=int(getattr(
                            settings, "QUESTION_STING_MAX_PER_VIDEO", 2,
                        )),
                        min_gap_s=float(getattr(
                            settings, "QUESTION_STING_MIN_GAP_S", 3.0,
                        )),
                        skip_windows=_overlay_skip,
                    ))
                except Exception as e:
                    logger.warning(f"Question sting skipped ({e})")

            # AJ — Impact frames: brief white flashes + radial speed-lines
            # at high-energy beats (end of hook, just before outro card).
            # Reads cumulative scene starts + cached beat times if
            # available so beat-aligned cuts get a punch too.
            if getattr(settings, "IMPACT_FRAME_ENABLED", True):
                try:
                    from core.impact_frame import build_overlays as _if
                    # Derive scene starts from the ORIGINAL scene_durations.
                    # Beat-sync may have shifted them by ≤0.4s — close
                    # enough for an impact-frame ±frame alignment.
                    _scene_starts: list[float] = []
                    if scene_durations:
                        _acc = 0.0
                        for _d in scene_durations:
                            _scene_starts.append(_acc)
                            _acc += float(_d)
                    _lay = getattr(self, "_outro_layout", None)
                    _outro_start: float | None = None
                    if _lay is not None and _lay.staggered:
                        first = (
                            _lay.next_video_teaser or _lay.channel_loop
                            or _lay.outro_card or _lay.replay_bait
                        )
                        if first is not None:
                            _outro_start = float(first.start)
                    if _outro_start is None and duration >= 4.0:
                        _outro_start = max(0.0, duration - 1.5)
                    sub_clips = list(sub_clips) + list(_if(
                        ImageClip=ImageClip,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        hook_dur=_hook_dur,
                        outro_start=_outro_start,
                        scene_starts=_scene_starts,
                        beat_times=getattr(self, "_beat_times_cache", None),
                        flash_dur_s=float(getattr(
                            settings, "IMPACT_FRAME_DURATION_S", 0.10,
                        )),
                        max_per_video=int(getattr(
                            settings, "IMPACT_FRAME_MAX_PER_VIDEO", 3,
                        )),
                        min_gap_s=float(getattr(
                            settings, "IMPACT_FRAME_MIN_GAP_S", 2.0,
                        )),
                        skip_windows=_overlay_skip,
                        intensity=float(getattr(
                            settings, "IMPACT_FRAME_INTENSITY", 0.85,
                        )),
                        speedlines=int(getattr(
                            settings, "IMPACT_FRAME_SPEEDLINES", 14,
                        )),
                    ))
                except Exception as e:
                    logger.warning(f"Impact frame skipped ({e})")

            # DC — Word-burst: large-scale pop on emphasis words. Tracks
            # which timestamps fired so DE doesn't double-pop.
            # Re-uses the ``_overlay_skip`` window set computed above
            # (hook + staggered outro slots) so we don't recompute the
            # same data twice. ``exclude_numbers`` is on whenever AC
            # (number_callout) is also active — otherwise both layers
            # would fire on the same digit-bearing word and stack into
            # a 1.4×+1.6× double-pop.
            burst_starts: set[float] = set()
            if getattr(settings, "WORD_BURST_ENABLED", True):
                try:
                    from core.word_burst import (
                        build_overlays as _wb,
                        pick_burst_words as _wb_pick,
                    )
                    _burst_dur_s = float(getattr(
                        settings, "WORD_BURST_DURATION_S", 0.42,
                    ))
                    for w in _wb_pick(
                        words,
                        skip_windows=_overlay_skip,
                        burst_dur=_burst_dur_s,
                        exclude_numbers=_number_callout_active,
                    ):
                        try:
                            burst_starts.add(float(w.get("start", 0.0)))
                        except (TypeError, ValueError):
                            pass
                    sub_clips = list(sub_clips) + list(_wb(
                        ImageClip=ImageClip, words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        burst_dur=_burst_dur_s,
                    ))
                except Exception as e:
                    logger.warning(f"word_burst skipped ({e})")

            # DE — Keyword cutaway flash on numbers / proper nouns. Skips
            # any timestamp already taken by DC.
            if getattr(settings, "KEYWORD_CUTAWAY_ENABLED", True):
                try:
                    from core.keyword_cutaway import build_overlays as _kc
                    sub_clips = list(sub_clips) + list(_kc(
                        ImageClip=ImageClip, words=words,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        skip_starts=burst_starts,
                        cutaway_dur=float(getattr(
                            settings, "KEYWORD_CUTAWAY_DURATION_S", 0.22
                        )),
                    ))
                except Exception as e:
                    logger.warning(f"keyword_cutaway skipped ({e})")

            # AK — Animated big-claim text reveal (typewriter + glitch).
            if getattr(settings, "TEXT_REVEAL_ENABLED", True):
                try:
                    from core.text_reveal import build_overlays as _reveal
                    sub_clips = list(sub_clips) + list(_reveal(
                        ImageClip=ImageClip,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        script=script or "", words=words,
                    ))
                except Exception as e:
                    logger.warning(f"Text reveal skipped ({e})")

            # CC — Carbon-style code-card overlays. Soft-fail if the
            # sidecar is empty / the topic isn't technical: the helper
            # returns ``[]`` and we don't add anything.
            if getattr(settings, "CODE_CARDS_ENABLED", False):
                try:
                    from core.code_card_overlays import build_overlays as _cc
                    sub_clips = list(sub_clips) + list(_cc(
                        ImageClip=ImageClip,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration,
                        video_id=video_id,
                        words=words,
                    ))
                except Exception as e:
                    logger.warning(f"Code cards skipped ({e})")

            # AB — On-screen citation overlay: pull cached research facts
            # for this topic and surface their source domains in the lower
            # third when the matching sentence is spoken.
            if getattr(settings, "CITATION_OVERLAY_ENABLED", True):
                try:
                    facts: list[str] = []
                    sources: list[dict] = []
                    try:
                        from core.research import _load_cache as _rload
                        from core.db import db as _db
                        from core.models import Video as _V
                        with _db.get_session() as _s:
                            v = _s.query(_V).filter_by(id=video_id).first()
                            topic = (v.topic if v else "") or ""
                        if topic:
                            from core.research import _topic_key as _tk
                            rcache = _rload()
                            rec = (rcache.get("by_topic") or {}).get(_tk(topic)) or {}
                            facts = list(rec.get("facts") or [])
                            sources = list(rec.get("sources") or [])
                    except Exception as e:
                        logger.debug(f"citation_overlay: research load failed ({e})")
                    if sources:
                        from core.citation_overlay import build_overlays as _co
                        sub_clips = list(sub_clips) + list(_co(
                            ImageClip=ImageClip,
                            width=self.WIDTH, height=self.HEIGHT,
                            duration_s=duration,
                            sources=sources, facts=facts, words=words,
                        ))
                except Exception as e:
                    logger.warning(f"Citation overlay skipped ({e})")
        else:
            chunks = self._split_chunks(script) or [script[:200]]
            total_chars = sum(len(c) for c in chunks)
            per = [max(1.5, duration * (len(c) / total_chars)) for c in chunks]
            scale = duration / sum(per)
            per = [d * scale for d in per]

            sub_clips = []
            t = 0
            for text, dur in zip(chunks, per):
                frame = self._render_subtitle_rgba(text)
                clip = ImageClip(frame).set_duration(dur).set_start(t)
                sub_clips.append(clip)
                t += dur

        # --- Hook overlay first HOOK_DURATION seconds ---
        hook_clip = None
        try:
            hook_text = self._hook_text_from_script(script)
            if hook_text:
                hook_frame = self._render_hook(hook_text)
                hook_dur = min(self.HOOK_DURATION, duration * 0.4)
                hook_clip = (
                    ImageClip(hook_frame)
                    .set_start(0)
                    .set_duration(hook_dur)
                    .crossfadeout(0.4)
                )
        except Exception as e:
            logger.warning(f"Hook render failed ({e})")

        # Hide chunk-subtitle clips while hook is on screen (avoid double-text).
        #
        # IMPORTANT: this rule was designed for the LEGACY chunked-subtitle
        # path where each clip is a SHORT phrase with its own discrete
        # ``start`` timestamp. In that mode, shifting a chunk's start to
        # ``hook_dur_used`` simply postpones one phrase.
        #
        # The UNIFIED karaoke layer (``_build_karaoke_clips``) returns a
        # single VideoClip spanning the whole video with ``start=0`` and
        # ``duration=voice.duration``. Applying ``set_start(hook_dur_used)``
        # to that clip shifts EVERY karaoke word forward by ~2.5s, so the
        # word that should highlight at composite-time t actually shows the
        # word for time t-hook_dur_used. That's the multi-second karaoke
        # desync caught at video_78 (audit found "сдыхает" highlighted ~2s
        # after voice had already moved on to "часов,").
        #
        # The hook overlay is rendered at frame CENTER over a dark backdrop
        # card; the karaoke band sits at the BOTTOM of the frame. They do
        # not visually overlap — so for the unified layer we simply leave
        # it untouched and let both render simultaneously, exactly the way
        # TikTok / Shorts pros do (centered claim + running karaoke).
        hook_dur_used = hook_clip.duration if hook_clip is not None else 0.0
        if hook_dur_used > 0:
            kept = []
            for c in sub_clips:
                # Unified-karaoke signature: starts at 0, spans full video.
                # Detect defensively (duration may differ by ε due to fps
                # rounding) and skip the trim entirely for these clips.
                is_unified = (
                    abs(float(getattr(c, "start", 0.0))) < 1e-3
                    and abs(float(getattr(c, "duration", 0.0)) - duration) < 0.5
                )
                if is_unified:
                    kept.append(c)
                    continue
                end = c.start + c.duration
                if end <= hook_dur_used:
                    continue  # fully under hook
                if c.start < hook_dur_used:
                    c = c.set_start(hook_dur_used).set_duration(max(0.05, end - hook_dur_used))
                kept.append(c)
            sub_clips = kept

        # Apply hook zoom-in to the background for the first HOOK_DURATION seconds.
        # This is a subtle "punch" effect proven to lift early retention.
        try:
            hz = hook_dur_used if hook_dur_used > 0 else 0.0
            if hz > 0.3 and self.HOOK_ZOOM_START > 1.001:
                z0, z1 = self.HOOK_ZOOM_START, self.HOOK_ZOOM_END

                def _zoom(get_frame, t):
                    # Linear zoom from z0 at t=0 to z1 at t=hz; no-op after.
                    import numpy as _np
                    frame = get_frame(t)
                    if t >= hz:
                        return frame
                    # Defensive: solid-color ColorClip backgrounds can yield non-image
                    # arrays (e.g. shape (1,1,3) int64) that PIL refuses. Normalize.
                    if frame.dtype != _np.uint8:
                        frame = _np.clip(frame, 0, 255).astype(_np.uint8)
                    if frame.ndim != 3 or frame.shape[0] < 4 or frame.shape[1] < 4:
                        # Too small (broadcast solid color) — broadcast to canvas size.
                        H = self.HEIGHT
                        W = self.WIDTH
                        if frame.ndim == 3 and frame.shape[2] >= 3:
                            color = frame.reshape(-1, frame.shape[2])[0, :3]
                        else:
                            color = _np.array([0, 0, 0], dtype=_np.uint8)
                        frame = _np.tile(color.reshape(1, 1, 3), (H, W, 1)).astype(_np.uint8)
                    ratio = z0 + (z1 - z0) * (t / hz)
                    H, W = frame.shape[:2]
                    nH, nW = int(H * ratio), int(W * ratio)
                    # Simple center crop via array slicing to stay cheap.
                    y0 = max(0, (nH - H) // 2)
                    x0 = max(0, (nW - W) // 2)
                    # Use PIL for resize to avoid adding opencv.
                    pil = Image.fromarray(frame).resize((nW, nH), Image.LANCZOS)
                    arr = _np.array(pil)
                    return arr[y0:y0 + H, x0:x0 + W]

                bg = bg.fl(_zoom)
        except Exception as e:
            logger.warning(f"Hook zoom failed ({e}); skipping")

        # Dynamic Zoom — резкие scale-cut скачки зума на границах предложений.
        # Создаёт эффект многокамерной съёмки (multi-cam) из одного B-roll:
        # нечётные сегменты = zoom 1.12x, чётные = 1.0x.
        # Работает поверх Ken Burns (плавный постоянный зум) и hook zoom.
        if getattr(settings, "DYNAMIC_ZOOM_ENABLED", True) and words:
            try:
                from core.dynamic_zoom import apply_dynamic_zoom as _dz
                bg, _dz_cuts = _dz(
                    bg,
                    words=words,
                    duration_s=float(duration),
                    zoom_amount=float(getattr(settings, "DYNAMIC_ZOOM_AMOUNT", 1.12)),
                    min_sentence_s=float(getattr(settings, "DYNAMIC_ZOOM_MIN_SENTENCE_S", 2.0)),
                    max_cuts=int(getattr(settings, "DYNAMIC_ZOOM_MAX_CUTS", 12)),
                )
                self._report.set("dynamic_zoom_cuts", _dz_cuts)
            except Exception as e:
                logger.warning(f"Dynamic zoom failed ({e})")

        # ZD — Satisfying Split Screen: ADHD-friendly B-roll в нижней
        # половине экрана (Subway Surfers / kinetic sand). Заменяет bg
        # на вертикальный стек [main_top | satisfying_bottom].
        # Per-overlay bandit: decide per-video whether split-screen
        # fires AND record the decision so retention can credit the
        # right arm later. Falls back to the static SPLIT_SCREEN_*
        # flag when the bandit itself is off (default).
        from core.overlay_bandits import pick as _ob_pick
        _split_fire = _ob_pick(video_id, "split_screen")
        if _split_fire:
            try:
                from core.satisfying_split import apply_satisfying_split as _split
                bg = _split(bg, duration=float(duration))
                self._report.set("split_screen_applied", True)
            except Exception as e:
                logger.debug(f"satisfying_split skipped ({e})")

        layers = [bg, *sub_clips]
        if hook_clip is not None:
            layers.append(hook_clip)

        # Subscribe overlay: 1.2s flashes at ~50% and ~85% of duration.
        # Proven to lift sub-rate; placed top so doesn't conflict with subtitles.
        try:
            if getattr(settings, "SUB_OVERLAY_ENABLED", True) and duration >= 8.0:
                SUB_DUR = 1.2
                sub_frame = self._render_subscribe_overlay()
                for at in (duration * 0.50, duration * 0.85):
                    if at + SUB_DUR > duration - 0.3:
                        continue
                    sub_clip = (
                        ImageClip(sub_frame)
                        .set_start(at)
                        .set_duration(SUB_DUR)
                        .crossfadein(0.18)
                        .crossfadeout(0.22)
                    )
                    layers.append(sub_clip)
        except Exception as e:
            logger.warning(f"Subscribe overlay skipped ({e})")

        # Outro card on a dedicated slot near the end — "Дальше: <next teaser>".
        # Helps swipe-loop. The exact slot is decided by ``outro_layout``
        # (staggered scheduler) so the outro_card, next_video_teaser and
        # replay_bait don't collide in the same 1.5s window.
        # Also TRIM subtitle clips so they don't show through the outro card.
        try:
            outro_text = (self._outro_text or "").strip() if hasattr(self, "_outro_text") else ""
            if outro_text and duration >= 4.0:
                OUTRO_DUR = 1.5
                # ``self._outro_layout`` was computed early at the
                # top of compose() so word-burst / number_callout /
                # other in-script overlays could already use it. Just
                # consume the result here.
                lay = getattr(self, "_outro_layout", None)
                if (lay is not None and lay.staggered
                        and lay.outro_card is not None):
                    start_t = lay.outro_card.start
                    outro_actual_dur = lay.outro_card.duration
                else:
                    # Legacy behaviour: outro pinned to the final 1.5s,
                    # other end-of-video overlays stack on top.
                    start_t = max(0.0, duration - OUTRO_DUR)
                    outro_actual_dur = OUTRO_DUR

                # Hide any subtitle / emoji-burst clips that would overlap the outro card.
                trimmed = []
                for c in sub_clips:
                    end = c.start + c.duration
                    if c.start >= start_t:
                        continue  # entirely under outro -> drop
                    if end > start_t:
                        c = c.set_duration(max(0.05, start_t - c.start))
                    trimmed.append(c)
                # Rebuild layers without the old sub_clips and with trimmed ones.
                layers = [l for l in layers if l not in sub_clips]
                layers.extend(trimmed)
                sub_clips = trimmed

                outro_frame = self._render_outro(outro_text)
                outro_clip = (
                    ImageClip(outro_frame)
                    .set_start(start_t)
                    .set_duration(outro_actual_dur)
                    .crossfadein(min(0.25, outro_actual_dur * 0.5))
                )
                layers.append(outro_clip)
        except Exception as e:
            logger.warning(f"Outro card skipped ({e})")

        # Channel-loop card: in the last ~2.5s show a "watch next" mini-card
        # with the channel's top video to keep viewers inside the ecosystem.
        # Placed in the UPPER third so it doesn't clash with the bottom outro.
        try:
            cl = getattr(self, "_channel_loop", None) or None
            if cl and cl.get("thumbnail_path") and duration >= 5.0:
                LOOP_DUR = min(2.5, duration * 0.25)
                # Staggered layout: channel_loop lives in the head
                # window alongside next_video_teaser (different
                # spatial regions). Falls back to the legacy
                # "last 2.5s" anchor if stagger isn't available.
                lay = getattr(self, "_outro_layout", None)
                if (lay is not None and lay.staggered
                        and lay.channel_loop is not None):
                    start_t = lay.channel_loop.start
                    loop_actual_dur = lay.channel_loop.duration
                else:
                    start_t = max(0.0, duration - LOOP_DUR)
                    loop_actual_dur = LOOP_DUR
                loop_frame = self._render_channel_loop(
                    cl["thumbnail_path"],
                    cl.get("title", ""),
                    kind=cl.get("kind", "past"),
                )
                loop_clip = (
                    ImageClip(loop_frame)
                    .set_start(start_t)
                    .set_duration(loop_actual_dur)
                    .crossfadein(min(0.3, loop_actual_dur * 0.4))
                )
                layers.append(loop_clip)
        except Exception as e:
            logger.warning(f"Channel-loop card skipped ({e})")

        # Top-edge progress bar — thin track that fills as the video plays.
        # Subtle commitment cue, +2-4pp watch-through in our A/B history.
        if getattr(settings, "PROGRESS_BAR_ENABLED", True):
            try:
                from core.progress_bar import build_overlays as _pb_build
                pb_clips = _pb_build(
                    ColorClip=ColorClip,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration=duration,
                    bar_height_px=int(getattr(
                        settings, "PROGRESS_BAR_HEIGHT_PX", 6,
                    )),
                    y_offset_px=int(getattr(
                        settings, "PROGRESS_BAR_Y_OFFSET_PX", 18,
                    )),
                )
                layers.extend(pb_clips)
            except Exception as e:
                logger.warning(f"progress_bar skipped ({e})")

        # BE — Loop Ending: morph the final ~0.45s into the first-frame
        # snapshot so YT's auto-replay is seamless and the viewer falls
        # into a second cycle without noticing.
        if getattr(settings, "LOOP_ENDING_ENABLED", True):
            try:
                from core.loop_ending import build_overlay as _loop_end
                loop_clip = _loop_end(
                    ImageClip=ImageClip, bg_clip=bg,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration_s=duration,
                    loop_dur=float(getattr(
                        settings, "LOOP_ENDING_DURATION_S", 0.45
                    )),
                )
                if loop_clip is not None:
                    layers.append(loop_clip)
            except Exception as e:
                logger.warning(f"loop_ending skipped ({e})")

        # DF — Next-video filmstrip teaser at the end (3 frames from prev
        # published video). Stacks with CF (replay-bait paints the message,
        # DF paints the visual proof) and channel_loop (DF is auto-picked
        # from DB; channel_loop is curated).
        if getattr(settings, "NEXT_VIDEO_TEASER_ENABLED", True):
            try:
                from core.next_video_teaser import build_overlay as _nvt
                nvt_clip = _nvt(
                    ImageClip=ImageClip, video_id=video_id,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration_s=duration,
                    teaser_dur=float(getattr(
                        settings, "NEXT_VIDEO_TEASER_DURATION_S", 1.6
                    )),
                )
                if nvt_clip is not None:
                    # Reposition into the staggered "head" slot so the
                    # teaser plays BEFORE the outro card instead of on
                    # top of it. next_video_teaser builds with the
                    # legacy "last teaser_dur seconds" anchor — we
                    # overwrite the start time here.
                    lay = getattr(self, "_outro_layout", None)
                    if (lay is not None and lay.staggered
                            and lay.next_video_teaser is not None):
                        try:
                            nvt_clip = (
                                nvt_clip
                                .set_start(lay.next_video_teaser.start)
                                .set_duration(lay.next_video_teaser.duration)
                            )
                        except Exception as _e:
                            logger.debug(
                                f"next_video_teaser restage failed ({_e}); "
                                "using legacy slot"
                            )
                    layers.append(nvt_clip)
            except Exception as e:
                logger.warning(f"next_video_teaser skipped ({e})")

        # CF — Replay-bait outro card on last ~1.0s. Stacks with BE
        # (BE makes the seam invisible; CF gives the conscious viewer a
        # reason to consciously rewatch).
        if getattr(settings, "REPLAY_BAIT_ENABLED", True):
            try:
                from core.replay_bait import build_overlay as _rb_build
                rb_clip = _rb_build(
                    ImageClip=ImageClip,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration_s=duration,
                    script=script or "",
                    outro_dur=float(getattr(
                        settings, "REPLAY_BAIT_DURATION_S", 1.0
                    )),
                )
                if rb_clip is not None:
                    layers.append(rb_clip)
            except Exception as e:
                logger.warning(f"replay_bait skipped ({e})")

        # FC — Subtle merch / product pill in the opposite corner from
        # next_video_teaser. Off by default; activates when
        # MERCH_OVERLAY_ENABLED + MERCH_PRODUCT_NAME are set.
        if getattr(settings, "MERCH_OVERLAY_ENABLED", False):
            try:
                from core.merch_overlay import build_overlay as _merch
                m_clip = _merch(
                    ImageClip=ImageClip,
                    video_w=self.WIDTH, video_h=self.HEIGHT,
                    duration_s=duration,
                )
                if m_clip is not None:
                    layers.append(m_clip)
            except Exception as e:
                logger.warning(f"merch_overlay skipped ({e})")

        # AJ — speed-ramp freeze frames at number-callout / retention dip
        # moments. Uses bg.get_frame to snapshot the moving B-roll then
        # holds it for ~0.25s while audio continues. Pure visual anchor.
        if getattr(settings, "SPEED_RAMP_ENABLED", True):
            try:
                from core.speed_ramp import (
                    find_ramp_seconds as _ramp_seconds,
                    build_overlays as _ramp_build,
                )
                retention_zones = []
                try:
                    from core.retention_curve import _load_cache as _rc_load
                    retention_zones = list(
                        (_rc_load().get("zones") or {}).get("common_zones") or []
                    )
                except Exception:
                    pass
                ramp_secs = _ramp_seconds(
                    script=script or "", words=words or [],
                    duration_s=duration,
                    retention_zones=retention_zones,
                )
                if ramp_secs:
                    layers.extend(_ramp_build(
                        ImageClip=ImageClip, bg_clip=bg,
                        width=self.WIDTH, height=self.HEIGHT,
                        duration_s=duration, seconds=ramp_secs,
                        ramp_dur=float(getattr(
                            settings, "SPEED_RAMP_DURATION_S", 0.25
                        )),
                    ))
            except Exception as e:
                logger.warning(f"Speed ramp skipped ({e})")

        # ZZ — pattern-interrupt overlays at retention dip seconds.
        # Brief glitch / flash frames that snap the viewer's attention back
        # exactly when this channel historically loses them.
        if getattr(settings, "PATTERN_INTERRUPT_ENABLED", True):
            try:
                from core.pattern_interrupt import build_overlays as _pi
                pi_clips = _pi(
                    ImageClip=ImageClip,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration_s=duration,
                    interrupt_dur=float(getattr(
                        settings, "PATTERN_INTERRUPT_DURATION_S", 0.08
                    )),
                )
                if pi_clips:
                    layers.extend(pi_clips)
            except Exception as e:
                logger.debug(f"pattern_interrupt skipped ({e})")

        # YY — channel watermark: persistent corner overlay with @handle
        # and optional logo. Pinned to the same corner every video so
        # repost-screenshots still attribute back to the channel.
        if getattr(settings, "WATERMARK_ENABLED", True):
            try:
                from core.watermark import build_watermark_overlay
                wm = build_watermark_overlay(
                    width=self.WIDTH, height=self.HEIGHT,
                    opacity=float(getattr(settings, "WATERMARK_OPACITY", 0.35)),
                    position=str(getattr(settings, "WATERMARK_POSITION", "top_right")),
                )
                if wm is not None:
                    layers.append(ImageClip(wm).set_duration(duration))
            except Exception as e:
                logger.debug(f"watermark skipped ({e})")

        # ZA — Quiz Card overlay: interactive question card with countdown
        # timer and reveal animation. Activates curiosity gap.
        if _ob_pick(video_id, "quiz_card"):
            try:
                from core.quiz_card import build_quiz_overlay as _quiz
                _quiz_clips = _quiz(
                    ImageClip=ImageClip,
                    script=script or "",
                    words=words,
                    width=self.WIDTH, height=self.HEIGHT,
                    duration_s=duration,
                )
                if _quiz_clips:
                    layers.extend(_quiz_clips)
                    self._report.set("quiz_card_placed", True)
            except Exception as e:
                logger.debug(f"quiz_card skipped ({e})")

        # ZB — Audio Waveform: dynamic neon equalizer above subtitles,
        # pulsating with the voiceover amplitude.
        if _ob_pick(video_id, "audio_waveform"):
            try:
                from core.audio_waveform import generate_waveform_clip as _wf
                _wf_clip = _wf(
                    audio_path=audio_path,
                    duration=duration,
                    fps=int(getattr(settings, "VIDEO_FPS", 30)),
                )
                if _wf_clip is not None:
                    layers.append(_wf_clip.set_start(0))
                    self._report.set("audio_waveform_enabled", True)
            except Exception as e:
                logger.debug(f"audio_waveform skipped ({e})")

        # ZC — Neon Border Glow: breathing luminous border around the
        # entire frame — premium cinematic feel, discourages swiping.
        if _ob_pick(video_id, "neon_glow"):
            try:
                from core.vignette_glow import generate_glow_clip as _glow
                _glow_clip = _glow(
                    duration=duration,
                    width=self.WIDTH, height=self.HEIGHT,
                    fps=int(getattr(settings, "VIDEO_FPS", 30)),
                )
                if _glow_clip is not None:
                    layers.append(_glow_clip.set_start(0))
                    self._report.set("neon_glow_enabled", True)
            except Exception as e:
                logger.debug(f"vignette_glow skipped ({e})")

        # Diagnostic: enumerate layers so we know what we'd have to
        # pre-render for a full-ffmpeg compose path. Logged once per
        # video, gated by FFMPEG_COMPOSE_PROBE to keep prod logs clean.
        if getattr(settings, "FFMPEG_COMPOSE_PROBE", False):
            try:
                from moviepy.video.VideoClip import ImageClip as _IC
                kinds: dict[str, int] = {}
                animated_pos = 0
                static_pos = 0
                for c in layers:
                    name = type(c).__name__
                    kinds[name] = kinds.get(name, 0) + 1
                    pos = getattr(c, "pos", None)
                    if callable(pos):
                        animated_pos += 1
                    else:
                        static_pos += 1
                logger.info(
                    f"compose_probe: {len(layers)} layers; kinds={kinds}; "
                    f"static_pos={static_pos} animated_pos={animated_pos}"
                )
                # Dump per-layer details to a sidecar yaml so we can
                # inspect after the run without flooding logs.
                import yaml as _yaml
                rows = []
                for i, c in enumerate(layers):
                    pos = getattr(c, "pos", None)
                    pos_repr = "fn" if callable(pos) else repr(pos)
                    rows.append({
                        "idx": i,
                        "kind": type(c).__name__,
                        "start": round(float(getattr(c, "start", 0) or 0), 3),
                        "duration": round(float(getattr(c, "duration", 0) or 0), 3),
                        "size": list(getattr(c, "size", None) or []),
                        "pos": pos_repr,
                        "has_mask": getattr(c, "mask", None) is not None,
                    })
                probe_path = self.output_dir / f"_compose_probe_{video_id}.yaml"
                probe_path.write_text(
                    _yaml.safe_dump(rows, sort_keys=False, allow_unicode=True),
                    encoding="utf-8",
                )
                logger.info(f"compose_probe: details → {probe_path.name}")

                # Per-layer get_frame timing. Wraps each layer's
                # ``get_frame`` so we measure exactly where moviepy's
                # write_videofile spends its 200s of Python overhead.
                # The wrapper accumulates wall-clock per layer index;
                # after write_videofile finishes we log the table.
                import time as _time
                _timings: dict[int, dict] = {}
                for i, c in enumerate(layers):
                    orig = c.get_frame
                    _timings[i] = {
                        "kind": rows[i]["kind"],
                        "duration": rows[i]["duration"],
                        "calls": 0,
                        "elapsed": 0.0,
                    }

                    def _wrap(t, _orig=orig, _idx=i):
                        t0 = _time.perf_counter()
                        try:
                            return _orig(t)
                        finally:
                            rec = _timings[_idx]
                            rec["calls"] += 1
                            rec["elapsed"] += _time.perf_counter() - t0

                    c.get_frame = _wrap
                # Stash so the post-write step can log + dump.
                self._compose_probe_timings = _timings
                self._compose_probe_video_id = video_id
            except Exception as e:
                logger.debug(f"compose_probe failed ({e})")

        # Audio fade-out — applied to `audio` BEFORE the stop-scroll /
        # brand-stamp concat operations so:
        #   1. the audible fade lands at the *end of voice* (not inside
        #      trailing silence of the brand stamp), and
        #   2. the post-concat composite audio stays the moviepy-default
        #      auto-shifted version, keeping karaoke in sync with voice.
        #
        # Karaoke desync history (fixed here): previously a second
        # `set_audio(audio.fx(...))` was called AFTER the stop-scroll
        # concat. That replaced the auto-shifted concat audio with the
        # un-shifted `audio` reference, so voice played STOP_SCROLL_DURATION_S
        # ahead of the karaoke layer baked into `layers`. The visible
        # symptom was karaoke words lighting up ~0.4s after they were
        # spoken. We now apply the fade once, before any concat.
        _LOOP_FADE_TAIL = 0.35
        if duration > _LOOP_FADE_TAIL + 1.0:
            try:
                audio = audio.fx(afx.audio_fadeout, _LOOP_FADE_TAIL)
            except Exception as e:
                logger.debug(f"audio fadeout skipped ({e})")

        video = CompositeVideoClip(layers, size=(self.WIDTH, self.HEIGHT)).set_audio(audio).set_duration(duration)

        # Stop-scroll opener — short static frame BEFORE the main video starts,
        # designed to halt the thumb while the viewer is still scrolling.
        # Plays silently (no audio attached) so the TTS hook lands on a fresh
        # ear right after the static frame ends.
        if getattr(settings, "STOP_SCROLL_ENABLED", True):
            try:
                ss_dur = float(getattr(settings, "STOP_SCROLL_DURATION_S", 0.4) or 0.4)
                ss_dur = max(0.15, min(1.0, ss_dur))
                hook_text = self._hook_text_from_script(script or "")
                ss_clip = None
                variant_id = "static_pop"
                # NN — visual hook variant pool: one of static_pop / zoom_pulse
                # / flash_invert / slide_in_text / split_diag picked by bandit.
                # Falls back to legacy single-frame if the module is missing.
                if getattr(settings, "VISUAL_HOOK_POOL_ENABLED", True):
                    try:
                        from core.visual_hook import choose_and_build
                        variant_id, frames = choose_and_build(
                            hook_text, width=self.WIDTH, height=self.HEIGHT,
                            duration_s=ss_dur, video_id=video_id,
                            epsilon=float(getattr(settings, "VISUAL_HOOK_EPSILON", 0.20)),
                        )
                        sub_clips = [
                            ImageClip(f).set_duration(d) for f, d in frames
                        ]
                        ss_clip = concatenate_videoclips(sub_clips, method="compose")
                        # zoom_pulse adds a subtle scale ramp on top of the
                        # rendered frames — done here because moviepy is the
                        # right place for fx, not in pure-numpy land.
                        if variant_id == "zoom_pulse":
                            try:
                                ss_clip = ss_clip.fx(
                                    __import__("moviepy.video.fx.all",
                                               fromlist=["resize"]).resize,
                                    lambda t: 1.0 + 0.12 * (t / max(0.001, ss_dur)),
                                )
                            except Exception:
                                pass
                    except Exception as e:
                        logger.debug(f"visual_hook skipped ({e}); falling back")
                        ss_clip = None
                if ss_clip is None:
                    ss_frame = self._render_stop_scroll_frame(hook_text)
                    ss_clip = ImageClip(ss_frame).set_duration(ss_dur)
                video = concatenate_videoclips([ss_clip, video], method="compose")
                duration = duration + ss_dur
                logger.info(
                    f"Stop-scroll opener: variant={variant_id} "
                    f"{ss_dur:.2f}s '{hook_text[:40]}'"
                )
            except Exception as e:
                logger.warning(f"Stop-scroll opener skipped ({e})")

        # YY — outro brand stamp: 1.5s end-card with logo + handle. Concat'd
        # AFTER the main video but BEFORE the loop-fade so the very last
        # frame the viewer sees is the brand. Silent (no audio attached).
        if getattr(settings, "BRAND_STAMP_ENABLED", True):
            try:
                from core.watermark import build_brand_stamp
                stamp = build_brand_stamp(width=self.WIDTH, height=self.HEIGHT)
                if stamp is not None:
                    bs_dur = float(getattr(settings, "BRAND_STAMP_DURATION_S", 1.5))
                    bs_dur = max(0.5, min(3.0, bs_dur))
                    bs_clip = ImageClip(stamp).set_duration(bs_dur)
                    video = concatenate_videoclips([video, bs_clip], method="compose")
                    duration = duration + bs_dur
                    logger.info(f"Brand stamp: {bs_dur:.2f}s")
            except Exception as e:
                logger.debug(f"brand stamp skipped ({e})")

        # NEW: Subscribe CTA overlay (animated arrow + text in last 2 seconds)
        if getattr(settings, "SUB_OVERLAY_ENABLED", True):
            try:
                from core.subscribe_cta import add_subscribe_cta_to_video

                # Add CTA at end (last 2 seconds)
                cta_duration = 2.0
                video = add_subscribe_cta_to_video(
                    base_clip=video,
                    start_time=None,  # None = automatic (last 2s)
                    duration=cta_duration
                )
                logger.info(f"Subscribe CTA: added at end ({cta_duration}s)")
            except Exception as e:
                logger.warning(f"Subscribe CTA: failed ({e})")

        # Loop-perfect ending: visual fade-to-black on the last ~0.35s so
        # the YouTube auto-loop seam is invisible. When the seam is smooth,
        # viewers complete >100% (re-watches) — the strongest Shorts
        # retention signal.
        #
        # NOTE: audio fade-out is applied earlier (before the stop-scroll /
        # brand-stamp concats) so it lands at the end-of-voice, not inside
        # the trailing brand-stamp silence. Re-applying set_audio HERE used
        # to overwrite the auto-shifted concat audio with the un-shifted
        # `audio` variable and caused karaoke desync.
        try:
            from moviepy.video.fx.fadeout import fadeout as _vfadeout
            if duration > _LOOP_FADE_TAIL + 1.0:
                video = video.fx(_vfadeout, _LOOP_FADE_TAIL)
        except Exception as e:
            logger.debug(f"loop-fade tail skipped ({e})")

        # Encoder selection: hardware (NVENC/QSV) drops a 30s 1080×1920
        # short from ~15min to ~2-3min. We default to libx264 ultrafast
        # for portability; flip VIDEO_ENCODER=h264_nvenc in .env if a
        # supported GPU is present.
        _enc = str(getattr(settings, "VIDEO_ENCODER", "libx264")).lower()
        if _enc == "h264_nvenc":
            # NVENC: -preset p5 (medium/balanced), -tune hq, -rc vbr,
            # -cq 23 ≈ libx264 -crf 23 quality; -b:v 0 lets cq drive.
            _codec = "h264_nvenc"
            _preset = "p5"
            _ffmpeg_params = [
                "-rc", "vbr", "-cq", "23",
                "-b:v", "0", "-tune", "hq",
            ]
            logger.info("Encode: NVENC (h264_nvenc preset=p5 cq=23)")
        elif _enc == "h264_qsv":
            _codec = "h264_qsv"
            _preset = "medium"
            _ffmpeg_params = ["-global_quality", "23", "-look_ahead", "0"]
            logger.info("Encode: QSV (h264_qsv quality=23)")
        else:
            _codec = "libx264"
            _preset = "ultrafast"
            _ffmpeg_params = ["-crf", "23"]
            logger.info("Encode: libx264 ultrafast crf=23 (CPU)")

        # Split compose into setup vs encode-loop. moviepy's
        # write_videofile both composes each frame in Python (PIL +
        # numpy through every overlay layer) and pipes to ffmpeg. If
        # encode-loop dominates, we know the bottleneck is per-frame
        # Python overhead; hardware encoders won't help.
        # Atomic write: encode to a `.partial` sibling and rename only after
        # ``write_videofile`` returns. If the process crashes mid-encode
        # (Python 3.14 native crashes inside moviepy / NVENC are not unheard
        # of — see watchdog.ps1 docstring), only the ``.partial`` file is
        # left behind. Downstream resume logic ignores ``.partial`` and the
        # next compose run produces a clean MP4. Prior behaviour was to
        # write the half-finished encode straight to ``video_<id>.mp4``;
        # the container metadata still claimed full duration, but actual
        # video packets only covered ~60% of it, causing the visible
        # "freeze at 29s of 45s" bug seen on video_117 and video_118.
        # NOTE: extension must remain ``.mp4`` so ffmpeg can auto-detect the
        # container format. Inserting ``.partial`` *before* the extension
        # gives us both a distinct filename for atomic publish and a valid
        # ffmpeg output target.
        partial_path = out_path.with_name(out_path.stem + ".partial" + out_path.suffix)
        if partial_path.exists():
            try:
                partial_path.unlink()
            except Exception as e:
                logger.warning(f"Video: could not remove stale partial: {e}")
        def _write(codec, preset, ffmpeg_params):
            video.write_videofile(
                str(partial_path),
                fps=24,
                codec=codec,
                audio_codec="aac",
                preset=preset,
                ffmpeg_params=ffmpeg_params,
                logger=None,
                threads=1,
            )

        with _step_timer("pipeline.compose.write",
                         video_id=video_id,
                         duration_s=round(float(duration), 2),
                         encoder=_codec):
            try:
                _write(_codec, _preset, _ffmpeg_params)
            except Exception as _enc_err:
                # Hardware encoder unavailable at runtime (missing/old GPU
                # driver, NVENC API mismatch, GPU busy). Mirror bg_prebake:
                # fall back to libx264 once instead of failing the whole
                # compose. GPU resumes automatically once the driver works.
                if _codec == "libx264":
                    raise
                logger.warning(
                    f"Encode: {_codec} failed ({_enc_err}); "
                    f"retrying with libx264 ultrafast crf=23 (CPU)"
                )
                try:
                    if partial_path.exists():
                        partial_path.unlink()
                except Exception:
                    pass
                _codec = "libx264"
                _write("libx264", "ultrafast", ["-crf", "23"])

        voice.close()
        video.close()

        # Final audio safety net — ``audio_post.normalize_voice``
        # only loudnorms the TTS track. Once the composer mixes in
        # background music + SFX + whoosh stingers the *sum* can
        # exceed the QG -0.5 dBTP ceiling even when each component
        # is fine on its own. Apply a transparent ``alimiter`` over
        # the muxed audio (video stream is copied through, so this
        # adds only a few seconds and never re-encodes the picture).
        # Failures are non-fatal: we fall through to the un-limited
        # audio and let QG decide.
        try:
            from core.audio_finalizer import apply_final_limiter
            apply_final_limiter(partial_path)
        except Exception as e:
            logger.warning(f"audio_finalizer: skipped ({e})")

        # Atomic publish: ``os.replace`` is atomic on the same filesystem on
        # both Windows and POSIX. Either the final ``out_path`` is the new
        # complete file or it stays whatever it was before this compose.
        os.replace(partial_path, out_path)
        logger.info(f"Video: saved to {out_path}")

        # Dump per-layer compose timing if the probe was enabled. Logs
        # top-10 slowest layers + writes a sidecar yaml with the full
        # table so we can spot which layers dominate the 200s overhead.
        probe_timings = getattr(self, "_compose_probe_timings", None)
        if probe_timings:
            try:
                import yaml as _yaml
                ranked = sorted(
                    [{"idx": idx, **rec} for idx, rec in probe_timings.items()],
                    key=lambda r: r["elapsed"], reverse=True,
                )
                total = sum(r["elapsed"] for r in ranked)
                logger.info(
                    f"compose_probe: per-layer get_frame total={total:.1f}s "
                    f"across {len(ranked)} layers"
                )
                for r in ranked[:10]:
                    pct = (r["elapsed"] / total * 100) if total else 0
                    avg_ms = (r["elapsed"] / r["calls"] * 1000) if r["calls"] else 0
                    logger.info(
                        f"compose_probe  [{r['idx']:02d}] {r['kind']:16s} "
                        f"dur={r['duration']:5.1f}s  "
                        f"calls={r['calls']:5d}  "
                        f"elapsed={r['elapsed']:6.2f}s ({pct:5.1f}%)  "
                        f"avg={avg_ms:.2f}ms"
                    )
                probe_yaml = (
                    self.output_dir
                    / f"_compose_probe_timing_{self._compose_probe_video_id}.yaml"
                )
                probe_yaml.write_text(
                    _yaml.safe_dump(
                        {"total_s": round(total, 3), "layers": ranked},
                        sort_keys=False, allow_unicode=True,
                    ),
                    encoding="utf-8",
                )
                logger.info(f"compose_probe: timings → {probe_yaml.name}")
            except Exception as e:
                logger.debug(f"compose_probe timing dump failed ({e})")
            finally:
                self._compose_probe_timings = None

        # Flush per-render report. Best-effort — failure to persist must
        # never prevent returning the freshly-rendered MP4.
        try:
            self._report.set("output_path", str(out_path))
            self._report.flush()
        except Exception as e:
            logger.debug(f"render_report flush skipped ({e})")

        return str(out_path)


video_composer = VideoComposer()
