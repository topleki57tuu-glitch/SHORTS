"""Regression: ElevenLabs must produce a real WAV file (not MP3-in-WAV-shell).

Bug history (2026-05): on free-tier ElevenLabs, ``output_format="pcm_22050"``
is silently ignored — the API returns MP3 instead. We were writing those
MP3 bytes verbatim into ``wave.writeframes()``, producing a file that
*claimed* to be a WAV at 22050 Hz but whose data chunk was MP3.
Downstream readers (Whisper, ffmpeg) decoded the MP3 anyway, but
Whisper's word timestamps lived in a "fake time domain" where the WAV
duration was ~38s while the audio physically played for ~17s — so every
karaoke caption appeared at the wrong moment.

Fix: request MP3 explicitly (``mp3_44100_128`` is universally
available) and decode to true PCM via ffmpeg before handing the bytes
back to the caller's ``wave.open`` writer.
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest

from core import tts_service as tts


def test_mp3_to_pcm_passes_correct_ffmpeg_args():
    """Verify the ffmpeg invocation: mono 22050 Hz s16le PCM, stdin/stdout."""
    fake_pcm = b"\x00\x01" * 100  # 200 bytes of dummy PCM
    fake_proc = MagicMock(returncode=0, stdout=fake_pcm, stderr=b"")

    with patch("core.tts_service.subprocess.run", return_value=fake_proc) as run:
        out = tts._mp3_to_pcm(b"fake-mp3-bytes", sample_rate=22050)

    assert out == fake_pcm
    args = run.call_args[0][0]
    # First arg is the ffmpeg binary (resolved at runtime — may be an
    # imageio_ffmpeg-bundled absolute path or plain "ffmpeg"). The
    # important thing is the CLI flags below.
    assert "ffmpeg" in args[0].lower()
    assert "-ar" in args
    assert args[args.index("-ar") + 1] == "22050"
    assert "-ac" in args
    assert args[args.index("-ac") + 1] == "1"
    assert "pcm_s16le" in args
    assert "s16le" in args  # -f s16le -> raw PCM, no WAV header
    # Stdin must be the MP3 bytes (not a file path).
    assert run.call_args.kwargs["input"] == b"fake-mp3-bytes"


def test_mp3_to_pcm_raises_on_empty_input():
    """Empty MP3 stream should not silently produce empty PCM."""
    with pytest.raises(RuntimeError, match="empty audio stream"):
        tts._mp3_to_pcm(b"")


def test_mp3_to_pcm_raises_on_ffmpeg_failure():
    """ffmpeg non-zero exit must propagate as a clear error."""
    fake_proc = MagicMock(returncode=1, stdout=b"", stderr=b"Invalid data found")

    with patch("core.tts_service.subprocess.run", return_value=fake_proc):
        with pytest.raises(RuntimeError, match="ffmpeg MP3->PCM decode failed"):
            tts._mp3_to_pcm(b"garbage-not-mp3")


def test_eleven_synth_requests_mp3_format_not_pcm():
    """The convert_with_timestamps() call must ask for an MP3 format (free-tier safe).

    Newer code path uses ``convert_with_timestamps`` (returns audio + char
    alignment). The output format must still be MP3 because pcm_* is
    gated behind Tier 1+ on ElevenLabs.
    """
    fake_client = MagicMock()
    # Simulate convert_with_timestamps response: base64-encoded MP3 + no alignment
    # (None alignment exercises the "audio-only" sub-branch).
    import base64
    fake_resp = MagicMock()
    fake_resp.audio_base_64 = base64.b64encode(b"\xff\xfb\x00" * 50).decode()
    fake_resp.alignment = None
    fake_resp.normalized_alignment = None
    fake_client.text_to_speech.convert_with_timestamps.return_value = fake_resp

    with patch("core.tts_service._mp3_to_pcm", return_value=b"PCM_OK") as decode:
        svc = tts.TTSService.__new__(tts.TTSService)  # skip __init__ side effects
        pcm, alignment = svc._eleven_synth(fake_client, "hello", "voice-id-123")

    assert pcm == b"PCM_OK"
    assert alignment is None  # no char data supplied
    decode.assert_called_once()
    call_kwargs = fake_client.text_to_speech.convert_with_timestamps.call_args.kwargs
    fmt = call_kwargs.get("output_format", "")
    assert fmt.startswith("mp3_"), (
        f"output_format must be MP3 (free-tier safe), got: {fmt!r}"
    )
    assert not fmt.startswith("pcm_"), (
        "pcm_* formats are gated behind Tier 1+ and silently fall back to MP3 "
        "— must never be requested."
    )
