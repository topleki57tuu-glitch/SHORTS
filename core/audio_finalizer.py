"""
Final audio safety net applied to the muxed MP4 right before the
atomic publish step in :mod:`core.video_composer`.

Why this exists
---------------
``core.audio_post.normalize_voice`` runs EBU R128 *single-pass*
loudnorm on the **TTS track only**, with ``TP=-1.5``. That guards
the voice from clipping on its own. But the composer mixes voice
with **background music + SFX + whoosh stingers**, and the sum can
exceed the QG ceiling (-0.5 dBTP) even when each component is well
below it. Real-world failures observed in production logs:

    Quality gate FAILED for video 117: audio clipping (peak=-0.5dBFS)
    Quality gate FAILED for video 118: audio clipping (peak=-0.4dBFS)
    Quality gate FAILED for video 119: audio true-peak clipping (true_peak=0.2dBTP)

The fix is the standard broadcast workflow: a final true-peak
limiter on the **muxed mix** that hard-caps the output. ``alimiter``
is transparent at these levels (we only nudge the loudest peaks)
and the video stream is copied through with ``-c:v copy`` so it's
fast (~3-8s) and lossless for the picture.

The pass is applied to the ``.partial`` file before
``os.replace`` makes it the published asset, so failure modes are
clean: if the limiter pass fails for any reason we fall through to
the original (already-encoded) audio and let QG decide. We never
republish a worse file than what came in.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from core.logger import logger


def _ffmpeg_bin() -> str:
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


# Default alimiter ceiling. ``limit=0.85`` ≈ -1.4 dBFS hard ceiling,
# which after intersample-peak reconstruction lands at roughly
# -1.0 to -1.2 dBTP — comfortably under the QG -0.5 dBTP gate
# while remaining transparent on speech-heavy content.
_DEFAULT_LIMIT = 0.85


def apply_final_limiter(mp4_path: str | Path,
                          limit: float = _DEFAULT_LIMIT,
                          timeout_s: int = 60) -> bool:
    """Run ``alimiter`` over the audio of ``mp4_path`` in place.

    The video stream is copied byte-for-byte (``-c:v copy``) so this
    is a pure audio-only pass and finishes in seconds even on long
    Shorts.

    Returns ``True`` on success (file was updated), ``False`` on any
    failure (file is left untouched).
    """
    src = Path(mp4_path)
    if not src.exists() or src.stat().st_size < 100_000:
        return False

    ff = _ffmpeg_bin()
    tmp = src.with_suffix(src.suffix + ".lim.mp4")

    cmd = [
        ff, "-y", "-loglevel", "error",
        # Regenerate PTS so the new AAC stream lines up with video
        # without a few-ms drift caused by the encoder priming delay
        # of the *original* AAC stream being baked into the source
        # ``edts/elst`` atoms. Without these flags, re-encoding only
        # the audio (``-c:v copy`` + ``-c:a aac``) leaves the video
        # track on the original timeline while the audio gets a new
        # priming delay, producing a perceptible (~20-50ms) lip-sync
        # offset on long-form Shorts.
        "-fflags", "+genpts",
        "-avoid_negative_ts", "make_zero",
        "-i", str(src),
        # Video stream: passthrough, no re-encode.
        "-c:v", "copy",
        # Audio: ``aresample=async=1:first_pts=0`` keeps audio
        # aligned to the video PTS even when the limiter pads
        # samples. ``alimiter`` itself is sample-accurate; the
        # resampler is the safety belt.
        "-af",
        f"aresample=async=1:first_pts=0,"
        f"alimiter=limit={limit:.3f}:level=disabled",
        "-c:a", "aac", "-b:a", "192k",
        # Preserve original 44.1kHz/mono so the AAC encoder doesn't
        # silently resample (which would shift sample boundaries).
        "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        str(tmp),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True,
                        timeout=timeout_s)
    except subprocess.TimeoutExpired:
        logger.warning(f"audio_finalizer: limiter timed out on {src.name}")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    except subprocess.CalledProcessError as e:
        # Capture stderr tail so we know why ffmpeg refused.
        err = (e.stderr or b"").decode("utf-8", errors="replace")[-400:]
        logger.warning(f"audio_finalizer: ffmpeg failed on {src.name}: {err}")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    except Exception as e:
        logger.warning(f"audio_finalizer: unexpected error ({e})")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False

    # Sanity check the limiter output before replacing.
    if not tmp.exists() or tmp.stat().st_size < 100_000:
        logger.warning(f"audio_finalizer: limiter output too small for "
                        f"{src.name}; keeping original")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False

    try:
        tmp.replace(src)
        logger.info(f"audio_finalizer: applied alimiter (limit={limit}) to "
                     f"{src.name}")
        return True
    except Exception as e:
        logger.warning(f"audio_finalizer: replace failed ({e})")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


__all__ = ["apply_final_limiter"]
