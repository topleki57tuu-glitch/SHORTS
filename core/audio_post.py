"""
Audio post-processing for TTS output.
Applies high-pass + loudness normalization (EBU R128 loudnorm) via ffmpeg
to make voice consistent and broadcast-friendly.
"""

import shutil
import subprocess
from pathlib import Path

from config import settings
from core.logger import logger


def _ffmpeg_bin() -> str:
    # imageio-ffmpeg ships an ffmpeg binary; prefer it for portability.
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def normalize_voice(in_path: str) -> str:
    """Run high-pass + loudnorm in-place. Returns the same path on success.
    On any failure, returns the original input untouched.
    """
    if not settings.AUDIO_NORMALIZE:
        return in_path

    src = Path(in_path)
    if not src.exists():
        return in_path

    tmp = src.with_suffix(src.suffix + ".norm" + src.suffix)
    ff = _ffmpeg_bin()
    hp = int(settings.AUDIO_HIGHPASS_HZ)
    lufs = float(settings.AUDIO_LOUDNESS_LUFS)
    af = f"highpass=f={hp},loudnorm=I={lufs}:TP=-1.5:LRA=11"

    cmd = [
        ff, "-y", "-loglevel", "error",
        "-i", str(src),
        "-af", af,
        "-ar", "44100",
        "-ac", "1",
        str(tmp),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        tmp.replace(src)
        logger.info(f"Audio: normalized -> {lufs} LUFS, hp={hp}Hz ({src.name})")
        return str(src)
    except Exception as e:
        logger.warning(f"Audio normalize failed ({e}); using raw TTS output")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return in_path
