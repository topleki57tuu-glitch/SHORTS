"""
Post-render audio validation — catch silent / music-less videos before publish.

Why this exists
---------------
The video composer mixes voice + ducked music + SFX into one composite track.
If any link in that chain silently fails (ffmpeg sidechain producing a
truncated WAV, music_files empty after a path typo, moviepy CompositeAudioClip
quirk, etc.), the published video has voice but no music — a quality regression
that previously went unnoticed because the upload step has no audio gate.

Two independent checks
----------------------
1. ``has_audio_track`` — basic sanity: the MP4 actually contains a non-trivial
   audio stream. Catches "completely silent video" failures.

2. ``has_background_music`` — heuristic: chunked RMS analysis. Voice-only
   tracks have natural pauses where RMS drops to ~0; tracks with background
   music never fully silence (music fills the gaps). We check the **minimum
   RMS across all 1-second chunks** — if it's above a small threshold, music
   is mixed in; if it's near zero, music is missing.

Both functions return ``(ok: bool, info: dict)`` so the caller can log
diagnostic detail without re-reading the file.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from core.logger import logger


_DECODE_FPS = 16000  # mono 16 kHz is plenty for RMS analysis


def _load_audio_array(video_path: str | Path) -> tuple[np.ndarray, float] | None:
    """Return (mono float32 samples, duration_s) or None on any failure.

    Uses ffmpeg directly (via ``imageio_ffmpeg``, already a pipeline dep) to
    decode any container (mp4, wav, mkv, ...) into a mono ``s16le`` PCM
    stream that we read straight from stdout. Sidesteps moviepy's
    ``to_soundarray`` which is broken on Python 3.14 (numpy API change).
    """
    p = Path(video_path)
    if not p.exists() or p.stat().st_size == 0:
        return None
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:
        logger.debug(f"audio_validate: ffmpeg not available ({e})")
        return None

    cmd = [
        ff, "-v", "error", "-i", str(p),
        "-vn", "-ac", "1", "-ar", str(_DECODE_FPS),
        "-f", "s16le", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
    except Exception as e:
        logger.debug(f"audio_validate: ffmpeg run failed for {p}: {e}")
        return None
    if proc.returncode != 0 or not proc.stdout:
        # Empty stdout means no audio stream at all (or fully muted track
        # ffmpeg refused to decode). Either way, treat as "no audio".
        return None

    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return None
    duration = samples.size / float(_DECODE_FPS)
    return samples, duration


def has_audio_track(video_path: str | Path, *, min_rms: float = 0.001) -> tuple[bool, dict]:
    """Check the video has a non-silent audio stream.

    Returns (ok, info). ``ok`` is False if the file is missing, has no audio,
    or the entire track is silent (overall RMS < ``min_rms``).
    """
    p = Path(video_path)
    if not p.exists():
        return False, {"reason": "file_missing", "path": str(p)}

    loaded = _load_audio_array(p)
    if loaded is None:
        return False, {"reason": "no_audio_stream"}

    arr, duration = loaded
    rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
    info = {"duration_s": duration, "overall_rms": rms}
    if rms < min_rms:
        info["reason"] = "silent_track"
        return False, info
    return True, info


def has_background_music(
    video_path: str | Path,
    *,
    chunk_s: float = 1.0,
    min_chunk_rms: float = 0.005,
    max_silent_chunk_ratio: float = 0.15,
) -> tuple[bool, dict]:
    """Heuristic: detect whether music is mixed under the voice.

    We slice the audio into 1-second chunks and compute per-chunk RMS.
    Voice-only tracks have many chunks where speech pauses → RMS drops near
    zero. Tracks with background music maintain audible RMS in every chunk.

    A track passes if **at most** ``max_silent_chunk_ratio`` of its chunks
    fall below ``min_chunk_rms``. Default 15% tolerates: short intro/outro
    silence, fadeouts, and legitimate dramatic pauses.

    Returns (ok, info). ``info`` contains diagnostic stats so the caller can
    log a meaningful message and reason.
    """
    p = Path(video_path)
    if not p.exists():
        return False, {"reason": "file_missing", "path": str(p)}

    loaded = _load_audio_array(p)
    if loaded is None:
        return False, {"reason": "no_audio_stream"}

    arr, duration = loaded
    if arr.ndim == 2:
        arr = arr.mean(axis=1)
    arr = arr.astype(np.float32)

    fps = int(round(len(arr) / duration)) if duration > 0 else 44100
    chunk_n = max(1, int(fps * chunk_s))
    n_chunks = max(1, len(arr) // chunk_n)
    rms_values = []
    for i in range(n_chunks):
        seg = arr[i * chunk_n:(i + 1) * chunk_n]
        if seg.size == 0:
            continue
        rms_values.append(float(np.sqrt(np.mean(seg ** 2))))

    if not rms_values:
        return False, {"reason": "no_chunks", "duration_s": duration}

    silent_chunks = sum(1 for r in rms_values if r < min_chunk_rms)
    silent_ratio = silent_chunks / len(rms_values)
    info = {
        "duration_s": duration,
        "chunks": len(rms_values),
        "silent_chunks": silent_chunks,
        "silent_ratio": round(silent_ratio, 3),
        "min_rms": round(min(rms_values), 5),
        "max_rms": round(max(rms_values), 5),
        "avg_rms": round(float(np.mean(rms_values)), 5),
    }
    if silent_ratio > max_silent_chunk_ratio:
        info["reason"] = "music_missing"
        return False, info
    return True, info


def validate_render(video_path: str | Path, *, music_required: bool = True) -> tuple[bool, dict]:
    """Combined check: video has audio AND (optionally) background music.

    Returns (ok, info). Logs a warning on failure with diagnostic stats so the
    pipeline operator can immediately see why a video was rejected.
    """
    ok_audio, info_audio = has_audio_track(video_path)
    if not ok_audio:
        logger.warning(
            f"audio_validate: FAIL audio_track {Path(video_path).name} -> {info_audio}"
        )
        return False, {"check": "audio_track", **info_audio}

    if not music_required:
        return True, {"check": "audio_track_only", **info_audio}

    ok_music, info_music = has_background_music(video_path)
    if not ok_music:
        logger.warning(
            f"audio_validate: FAIL background_music {Path(video_path).name} -> {info_music}"
        )
        return False, {"check": "background_music", **info_music}

    logger.info(
        f"audio_validate: OK {Path(video_path).name} "
        f"(silent_ratio={info_music['silent_ratio']}, min_rms={info_music['min_rms']})"
    )
    return True, {"check": "background_music", **info_music}
