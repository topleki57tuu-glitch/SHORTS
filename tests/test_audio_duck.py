"""Smoke tests for core.audio_duck — fail-safe behaviours only.

Full ffmpeg integration is exercised by the live pipeline; these tests
verify guard rails that should never call ffmpeg.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.audio_duck import duck_music  # noqa: E402


def test_returns_none_when_music_missing(tmp_path):
    voice = tmp_path / "voice.wav"
    voice.write_bytes(b"RIFF" + b"\0" * 100)
    out = duck_music(
        music_path=str(tmp_path / "no_such_music.mp3"),
        voice_path=str(voice),
        out_path=str(tmp_path / "out.wav"),
    )
    assert out is None


def test_returns_none_when_voice_missing(tmp_path):
    music = tmp_path / "music.mp3"
    music.write_bytes(b"ID3" + b"\0" * 100)
    out = duck_music(
        music_path=str(music),
        voice_path=str(tmp_path / "no_such_voice.wav"),
        out_path=str(tmp_path / "out.wav"),
    )
    assert out is None


def test_creates_output_directory(tmp_path):
    """Even on failure path, the parent dir creation should not crash."""
    music = tmp_path / "m.mp3"
    music.write_bytes(b"x" * 10)
    voice = tmp_path / "v.wav"
    voice.write_bytes(b"x" * 10)
    nested_out = tmp_path / "nested" / "deep" / "out.wav"
    # ffmpeg will fail on bogus inputs, but we're checking no crash.
    result = duck_music(
        music_path=str(music),
        voice_path=str(voice),
        out_path=str(nested_out),
    )
    # Either ffmpeg refused (None) or it somehow succeeded (path returned).
    # Crucially: no uncaught exception, parent dir exists.
    assert nested_out.parent.exists()
    assert result is None or Path(result).exists()
