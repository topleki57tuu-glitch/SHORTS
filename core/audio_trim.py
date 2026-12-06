"""
Trim leading + trailing silence from a TTS audio file via ffmpeg.

Why: YouTube Shorts that end on dead air get skipped right before the loop
boundary, killing both retention AND loop-counts (which boost reach). Cutting
trailing silence makes the video end on the last spoken word, so the audio
"snaps" back to the start = smoother perceived loop = more replays.

Implementation: shells out to ffmpeg's `silenceremove` filter which is the
industry-standard, robust, and avoids the moviepy 2.x soundarray quirks.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from core.logger import logger


def trim_silence(
    audio_path: str,
    *,
    threshold_db: float = -40.0,
    pad_end_s: float = 0.12,
) -> str:
    """Overwrite `audio_path` with a head+tail-trimmed version.

    Strips silence below `threshold_db` from both ends, then re-pads the tail
    with `pad_end_s` of silence so the last spoken word doesn't feel chopped.
    Falls back to no-op on any error.
    """
    p = Path(audio_path)
    if not p.exists():
        return audio_path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        # Fallback to the binary bundled by moviepy/imageio.
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg = None
    if not ffmpeg:
        logger.debug("audio_trim: ffmpeg not available")
        return audio_path

    tmp = p.with_suffix(p.suffix + ".trim.tmp.mp3")
    thr = f"{threshold_db}dB"
    # start_periods=1 trims from the head until first non-silence;
    # stop_periods=-1 strips ALL trailing silence after content;
    # apad re-adds a short tail pad for natural breathing.
    af = (
        f"silenceremove=start_periods=1:start_duration=0.05:start_threshold={thr}"
        f":stop_periods=-1:stop_duration=0.3:stop_threshold={thr}"
        f",apad=pad_dur={pad_end_s}"
    )
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-i", str(p), "-af", af,
        "-c:a", "libmp3lame", "-b:a", "160k",
        str(tmp),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 1024:
            logger.debug(f"audio_trim: ffmpeg rc={r.returncode} err={r.stderr[:200]}")
            tmp.unlink(missing_ok=True)
            return audio_path
        old_size = p.stat().st_size
        new_size = tmp.stat().st_size
        p.unlink(missing_ok=True)
        tmp.replace(p)
        logger.info(
            f"audio_trim: {p.name} {old_size//1024}KB -> {new_size//1024}KB"
        )
    except subprocess.TimeoutExpired:
        logger.warning("audio_trim: ffmpeg timeout")
        tmp.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"audio_trim failed ({e})")
        tmp.unlink(missing_ok=True)
    return audio_path
