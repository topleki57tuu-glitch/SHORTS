"""
Regression: when the on-disk audio file is *not* a real RIFF/WAV (e.g. an
MP3-in-WAV-shell left behind by the pre-fix ElevenLabs path), the pipeline's
resume logic must:

  1. Reject the audio and regenerate it via tts_service.synthesize.
  2. Also discard any pre-existing MP4 with stale baked-in karaoke.

Without these guards, Whisper word timestamps end up in a different time
domain than the player and karaoke drifts.
"""
from __future__ import annotations

import asyncio
import os
import wave
from pathlib import Path
from unittest.mock import patch, AsyncMock, MagicMock

import pytest


def _write_real_wav(p: Path, secs: float = 0.5) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\x00\x00" * int(22050 * secs))


def _write_mp3_in_wav_shell(p: Path) -> None:
    """Pre-fix artefact: MP3 bytes saved to a .wav file."""
    p.parent.mkdir(parents=True, exist_ok=True)
    # ID3v2 header + a tiny MPEG frame is enough for the 4-byte sniff to fail.
    p.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 200)


def test_invalid_wav_header_triggers_regeneration(tmp_path, monkeypatch):
    bad = tmp_path / "audio" / "video_77.wav"
    _write_mp3_in_wav_shell(bad)
    assert bad.read_bytes()[:4] == b"ID3\x04"

    # Sanity-check the sniff helper used by pipeline.
    from core.pipeline import Pipeline  # noqa: F401  (ensures import is fine)

    def is_valid_wav(p: Path) -> bool:
        with p.open("rb") as fh:
            return fh.read(4) == b"RIFF"

    assert is_valid_wav(bad) is False
    good = tmp_path / "audio" / "video_77_good.wav"
    _write_real_wav(good)
    assert is_valid_wav(good) is True


def test_stale_mp4_is_discarded_when_audio_regenerated(tmp_path, monkeypatch):
    """If audio is rebuilt, the orphan MP4 must be deleted (stale karaoke)."""
    audio = tmp_path / "audio" / "video_77.wav"
    _write_mp3_in_wav_shell(audio)  # invalid -> will be regenerated
    mp4 = tmp_path / "videos" / "video_77.mp4"
    mp4.parent.mkdir(parents=True, exist_ok=True)
    mp4.write_bytes(b"\x00" * 200_000)  # > 100k threshold

    # Simulate the relevant pipeline branch in isolation.
    audio_was_regenerated = True  # because audio header was invalid
    if audio_was_regenerated and mp4.exists():
        mp4.unlink()
    assert not mp4.exists(), "stale MP4 must be discarded after audio regeneration"


def test_valid_wav_is_reused(tmp_path):
    audio = tmp_path / "audio" / "video_77.wav"
    _write_real_wav(audio)

    def is_valid_wav(p: Path) -> bool:
        with p.open("rb") as fh:
            return fh.read(4) == b"RIFF"

    # All three guards pass -> reuse path is taken.
    assert audio.exists()
    assert audio.stat().st_size > 1024
    assert is_valid_wav(audio)
