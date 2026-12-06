"""
Sidechain-duck background music under the voiceover via ffmpeg.

Current video_composer mixes music at a flat volume (MUSIC_VOLUME = 0.15).
That's a compromise: loud enough to hear in pauses, but masks the voice
during speech. Proper sidechain compression solves this: baseline music
volume can be raised (~0.30) because it's automatically ducked whenever
the voice is above a threshold — so music feels present in pauses and
recedes under speech. Net effect: cleaner vocals + more energy in gaps.

This module exposes `duck_music()` which produces a ducked WAV that
video_composer then mixes as-is.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import imageio_ffmpeg

from core.logger import logger


def duck_music(
    music_path: str,
    voice_path: str,
    out_path: str,
    *,
    music_volume: float = 0.30,
    threshold: float = 0.05,
    ratio: float = 8.0,
    attack_ms: float = 5.0,
    release_ms: float = 180.0,
    makeup_db: float = 1.0,  # ffmpeg range is [1, 64]; 1 = no makeup gain
) -> str | None:
    """Write a ducked music track to `out_path`. Returns path or None on failure.

    Parameters tuned for clear narration:
      - music_volume=0.30: base gain applied before ducking
      - threshold=0.05:    quite low — any voice triggers ducking
      - ratio=8:           aggressive — music is strongly attenuated
      - attack=5ms:        catches consonants quickly
      - release=180ms:     long enough to avoid pumping between syllables
    """
    try:
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        src = Path(music_path)
        voice = Path(voice_path)
        if not src.exists() or not voice.exists():
            return None
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        # Filter graph:
        #   [0:a] = music (gets volume pre-scaled, then ducked by [1:a])
        #   [1:a] = voice (sidechain key; unused in output mix)
        # Output = ducked music only; final voice+music mix happens in moviepy.
        fc = (
            f"[0:a]volume={music_volume}[m];"
            f"[m][1:a]sidechaincompress="
            f"threshold={threshold}:ratio={ratio}:"
            f"attack={attack_ms}:release={release_ms}:"
            f"makeup={makeup_db}[out]"
        )
        cmd = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src),
            "-i", str(voice),
            "-filter_complex", fc,
            "-map", "[out]",
            "-ac", "2", "-ar", "44100",
            str(out),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                              encoding="utf-8", errors="ignore")
        if proc.returncode != 0:
            logger.warning(f"audio_duck: ffmpeg failed rc={proc.returncode} err={proc.stderr[:200]}")
            return None
        if not out.exists() or out.stat().st_size < 1024:
            logger.warning("audio_duck: output missing/tiny")
            return None
        logger.info(f"audio_duck: ducked music -> {out.name}")
        return str(out)
    except Exception as e:
        logger.warning(f"audio_duck failed: {e}")
        return None
