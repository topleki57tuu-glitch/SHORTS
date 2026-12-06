"""Tests for audio validation gate.

Builds tiny synthetic WAV files (mono, 8 kHz) to exercise the chunked-RMS
music-presence heuristic without depending on real video assets:

  - voice-only: bursts of speech-like noise with long silences between
                them → many low-RMS chunks → must fail music check.
  - voice+music: voice bursts mixed with a low-amplitude continuous tone →
                no chunk fully silent → must pass.
  - silent: zeros only → must fail audio_track check.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import wave


FPS = 8000  # 8 kHz mono is enough for RMS heuristics


def _write_wav(path: Path, samples: np.ndarray) -> None:
    samples = np.clip(samples, -1.0, 1.0)
    pcm = (samples * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(FPS)
        wf.writeframes(pcm.tobytes())


def _voice_only(duration_s: float = 6.0) -> np.ndarray:
    """Speech-like: 0.3s bursts of noise separated by 1.7s of pure silence.

    Burst-to-silence ratio is intentionally low (~15%) so 1-second-chunked
    RMS analysis can clearly see the gaps — exactly the property the music
    presence heuristic relies on to flag voice-only tracks.
    """
    rng = np.random.default_rng(42)
    out = np.zeros(int(duration_s * FPS), dtype=np.float32)
    burst = int(0.3 * FPS)
    step = int(2.0 * FPS)
    for start in range(0, len(out) - burst, step):
        out[start:start + burst] = rng.normal(0, 0.3, size=burst).astype(np.float32)
    return out


def _voice_plus_music(duration_s: float = 5.0) -> np.ndarray:
    """Voice bursts as above, PLUS a quiet continuous sine ('music')."""
    voice = _voice_only(duration_s)
    t = np.arange(len(voice)) / FPS
    music = 0.05 * np.sin(2 * np.pi * 220 * t).astype(np.float32)  # quiet A3
    return voice + music


def _silent(duration_s: float = 5.0) -> np.ndarray:
    return np.zeros(int(duration_s * FPS), dtype=np.float32)


def test_voice_only_fails_music_check(tmp_path: Path) -> None:
    wav = tmp_path / "voice_only.wav"
    _write_wav(wav, _voice_only())

    from core.audio_validate import has_background_music
    ok, info = has_background_music(wav)
    assert ok is False, f"voice-only should fail music check, got info={info}"
    assert info["reason"] == "music_missing"
    # Voice-only must have a substantial fraction of silent chunks.
    assert info["silent_ratio"] > 0.15


def test_voice_plus_music_passes(tmp_path: Path) -> None:
    wav = tmp_path / "voice_music.wav"
    _write_wav(wav, _voice_plus_music())

    from core.audio_validate import has_background_music
    ok, info = has_background_music(wav)
    assert ok is True, f"voice+music should pass, got info={info}"
    # With continuous quiet music, no chunk should be fully silent.
    assert info["silent_ratio"] <= 0.15


def test_silent_track_fails_audio_check(tmp_path: Path) -> None:
    wav = tmp_path / "silent.wav"
    _write_wav(wav, _silent())

    from core.audio_validate import has_audio_track
    ok, info = has_audio_track(wav)
    assert ok is False, f"silent track should fail audio check, got info={info}"
    assert info["reason"] == "silent_track"


def test_missing_file_fails(tmp_path: Path) -> None:
    from core.audio_validate import has_audio_track, has_background_music
    missing = tmp_path / "does_not_exist.wav"

    ok, info = has_audio_track(missing)
    assert ok is False and info["reason"] == "file_missing"

    ok, info = has_background_music(missing)
    assert ok is False and info["reason"] == "file_missing"


def test_validate_render_combined(tmp_path: Path) -> None:
    """Combined check: voice-only must fail; voice+music must pass."""
    from core.audio_validate import validate_render

    voice_only = tmp_path / "v.wav"
    _write_wav(voice_only, _voice_only())
    ok, info = validate_render(voice_only, music_required=True)
    assert ok is False
    assert info["check"] == "background_music"

    # With music_required=False, voice-only should pass (only audio_track check).
    ok, info = validate_render(voice_only, music_required=False)
    assert ok is True

    voice_music = tmp_path / "vm.wav"
    _write_wav(voice_music, _voice_plus_music())
    ok, info = validate_render(voice_music, music_required=True)
    assert ok is True
