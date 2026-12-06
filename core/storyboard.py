"""
AI-image storyboard mode (visual uniqueness).

Most AI Shorts feeds reuse the same 200 Pexels clips. Switching to
LLM-generated per-beat images gives the channel a visually distinct
identity. Architecture:

  1. Split script into N beats (sentence-level chunks).
  2. For each beat, ask the LLM for a tight visual-prompt (≤ 30 words,
     vertical 9:16, photo-realistic style, no text overlay).
  3. Pass the prompt to a pluggable backend (`OpenAIImageBackend` ships
     out of the box; user can register custom Replicate/SDXL/FLUX clients
     by subclassing `ImageBackend`).
  4. Animate each still into a 4-5s vertical mp4 with a slow Ken Burns
     pan-zoom — `compose_clip()` wraps ffmpeg.

Off by default (`STORYBOARD_ENABLED=False`) since each render costs API
quota. The pipeline keeps using Pexels/Pixabay until you flip the flag —
but the code path is fully unit-tested so flipping it is safe.
"""
from __future__ import annotations

import abc
import asyncio
import re
import shutil
import subprocess
from pathlib import Path

from config import settings
from core.logger import logger


_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = _ROOT / "output" / "storyboard"

DEFAULT_BEATS = 5
MIN_BEAT_CHARS = 20
MAX_BEAT_CHARS = 220


# --------------- beat extraction ---------------

def split_beats(script: str, target_count: int = DEFAULT_BEATS) -> list[str]:
    """Split a script into ≤ target_count narrative beats.

    Strategy: split on sentence boundaries, then merge short fragments to
    keep each beat self-contained (≥ MIN_BEAT_CHARS) and ≤ MAX_BEAT_CHARS.
    Strips any [A]:/[B]: dialog tags and CTA boilerplate.
    """
    if not script or not script.strip():
        return []
    # Strip dialog tags [A]: / [B]: anywhere they appear (they can be inline
    # for one-line dialog scripts as well as line-leading).
    cleaned = re.sub(r"\[[AB]\]:\s*", "", script.strip())
    sentences = [s.strip() for s in re.split(r"(?<=[\.!?…])\s+", cleaned) if s and s.strip()]
    if not sentences:
        return []
    # Commit a beat as soon as it crosses MIN_BEAT_CHARS — don't pack to MAX,
    # otherwise short scripts collapse into a single beat instead of giving
    # us multiple visual moments.
    beats: list[str] = []
    buf = ""
    for s in sentences:
        if not buf:
            buf = s
            continue
        if len(buf) < MIN_BEAT_CHARS:
            buf = (buf + " " + s).strip()
            continue
        # buf is long enough → commit it and start fresh with this sentence.
        beats.append(buf[:MAX_BEAT_CHARS])
        buf = s
    if buf:
        beats.append(buf[:MAX_BEAT_CHARS])
    # Coalesce / sample to target_count.
    if len(beats) <= target_count:
        return beats
    # Even-step downsampling preserves narrative flow.
    step = len(beats) / target_count
    out = [beats[int(i * step)] for i in range(target_count)]
    return out


# --------------- LLM prompt for image ---------------

_IMG_SYSTEM_RU = (
    "Ты пишешь короткие визуальные промпты для AI-image генератора (DALL-E / "
    "SDXL). Тебе дают одну реплику сценария. Ты возвращаешь ОДИН визуальный "
    "промпт (на английском, 15-30 слов): что в кадре, ракурс, освещение, стиль. "
    "Стиль: photo-realistic / cinematic, vertical 9:16, без текста и логотипов "
    "в кадре. Возвращай ТОЛЬКО промпт, без префиксов и пояснений."
)


async def make_image_prompt(beat_text: str) -> str:
    """LLM-generate a tight image prompt for a single beat. Falls back to a
    keyword-stuffed prompt on LLM failure (better than nothing)."""
    fallback = (
        f"cinematic photo-realistic vertical 9:16 scene depicting: "
        f"{beat_text[:120]}, soft lighting, shallow depth of field, no text"
    )
    if not beat_text or not beat_text.strip():
        return fallback
    try:
        from core.llm_service import llm_service
        raw = await llm_service.generate(beat_text.strip(), _IMG_SYSTEM_RU)
    except Exception as e:
        logger.warning(f"storyboard: image-prompt LLM failed ({e})")
        return fallback
    text = (raw or "").strip().strip('"').strip("'").split("\n", 1)[0]
    if len(text) < 12 or text.startswith("[MOCK"):
        return fallback
    # Append a fixed style tail to enforce vertical + no text.
    if "9:16" not in text.lower():
        text += ", vertical 9:16"
    if "no text" not in text.lower():
        text += ", no text in frame"
    return text[:300]


# --------------- backend abstraction ---------------

class ImageBackend(abc.ABC):
    """Pluggable image-generation backend. Subclass + register via
    `set_backend(MyBackend())` if you want SDXL / Replicate / FLUX etc."""

    @abc.abstractmethod
    def generate(self, prompt: str, out_path: Path, *, video_id: int) -> Path | None:
        """Render `prompt` to `out_path` (PNG/JPG). Return the saved path
        on success or None on failure. Must be safe to call from a thread
        (no asyncio dependency inside)."""


class OpenAIImageBackend(ImageBackend):
    """OpenAI Images (DALL-E 3) — uses the same API key as llm_service."""

    MODEL = "dall-e-3"
    SIZE = "1024x1792"   # closest portrait offered by DALL-E 3

    def generate(self, prompt: str, out_path: Path, *, video_id: int) -> Path | None:
        try:
            from openai import OpenAI
        except Exception as e:
            logger.warning(f"storyboard: openai import failed ({e})")
            return None
        api_key = getattr(settings, "OPENAI_API_KEY", "") or ""
        if not api_key:
            logger.debug("storyboard: OPENAI_API_KEY missing; skipping")
            return None
        try:
            client = OpenAI(api_key=api_key)
            resp = client.images.generate(
                model=self.MODEL,
                prompt=prompt,
                size=self.SIZE,
                n=1,
                quality="standard",
                response_format="url",
            )
            url = resp.data[0].url
            import requests
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(r.content)
            logger.info(f"storyboard: image saved -> {out_path.name}")
            return out_path
        except Exception as e:
            logger.warning(f"storyboard: image generation failed ({e})")
            return None


_backend: ImageBackend = OpenAIImageBackend()


def set_backend(b: ImageBackend) -> None:
    """Override the global backend (mostly used in tests / custom integrations)."""
    global _backend
    _backend = b


def get_backend() -> ImageBackend:
    return _backend


# --------------- still → vertical mp4 (Ken Burns) ---------------

def compose_clip(image_path: Path, out_mp4: Path, *, duration_s: float = 4.5,
                 zoom_to: float = 1.15) -> Path | None:
    """Wrap a still image in a slow Ken Burns mp4 (vertical 1080x1920).

    Uses ffmpeg's `zoompan` to gradually zoom from 1.0 to `zoom_to`.
    Returns the output path or None on failure.
    """
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:
        logger.warning(f"storyboard: ffmpeg unavailable ({e})")
        return None
    if not image_path.exists():
        logger.warning(f"storyboard: image not found {image_path}")
        return None
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    fps = 30
    frames = int(duration_s * fps)
    # zoompan steps from 1.0 -> zoom_to, anchored centre.
    zoom_expr = f"zoom='if(lte(zoom,1.0),{1.0:.4f}, zoom+{(zoom_to - 1.0) / max(1, frames):.6f})'"
    vf = (
        f"scale=1080:-1,"
        f"crop=1080:1920,"
        f"zoompan={zoom_expr}:d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps={fps}"
    )
    cmd = [
        ff, "-y", "-loglevel", "error",
        "-loop", "1", "-i", str(image_path),
        "-vf", vf,
        "-t", f"{duration_s:.2f}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-r", str(fps),
        str(out_mp4),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        return out_mp4
    except Exception as e:
        logger.warning(f"storyboard: ffmpeg compose failed ({e})")
        return None


# --------------- top-level flow ---------------

async def compose_storyboard(script: str, video_id: int,
                              beats: int = DEFAULT_BEATS) -> list[Path]:
    """Generate per-beat images + Ken-Burns mp4 clips. Returns list of
    mp4 paths in beat order. Empty list if disabled / no script.
    """
    if not getattr(settings, "STORYBOARD_ENABLED", False):
        return []
    if not script:
        return []
    beat_texts = split_beats(script, target_count=beats)
    if not beat_texts:
        return []

    out_dir = OUTPUT_DIR / str(video_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    backend = get_backend()
    clips: list[Path] = []

    # Generate prompts in parallel; image gen is sync so we run it in threads.
    prompts = await asyncio.gather(
        *[make_image_prompt(b) for b in beat_texts],
        return_exceptions=True,
    )
    for idx, (beat, prompt) in enumerate(zip(beat_texts, prompts), 1):
        if isinstance(prompt, Exception) or not prompt:
            continue
        img_path = out_dir / f"beat_{idx:02d}.png"
        rendered = await asyncio.to_thread(
            backend.generate, prompt, img_path, video_id=video_id
        )
        if not rendered or not img_path.exists():
            continue
        mp4_path = out_dir / f"beat_{idx:02d}.mp4"
        composed = await asyncio.to_thread(compose_clip, img_path, mp4_path)
        if composed:
            clips.append(composed)
    logger.info(
        f"storyboard: video {video_id} -> {len(clips)}/{len(beat_texts)} beat clips"
    )
    return clips


def cleanup_video_dir(video_id: int) -> None:
    """Best-effort cleanup of a single video's storyboard dir."""
    target = OUTPUT_DIR / str(video_id)
    if target.exists():
        try:
            shutil.rmtree(target)
        except Exception as e:
            logger.debug(f"storyboard cleanup failed for {video_id} ({e})")
