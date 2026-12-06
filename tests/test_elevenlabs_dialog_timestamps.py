"""
Regression: dialog-mode ElevenLabs synthesis must produce a single
sidecar JSON whose word timings span the *concatenated* WAV duration —
i.e. segment 2's first word must come AFTER segment 1's last word, not
overlap at t=0.

Without correct cum_secs offsetting, the karaoke layer would highlight
all dialog A words simultaneously with all dialog B words → visually
broken.
"""
from __future__ import annotations

import base64
import json
import sys
import types
import wave
from pathlib import Path

import pytest


def _fake_pcm_bytes(n_frames: int = 11025) -> bytes:
    """Synthetic 22050 Hz mono s16 silence — used as fake MP3 stand-in."""
    return b"\x00\x00" * n_frames


def _install_fake_eleven_dialog(synth_calls: list, fake_alignments: list[dict]):
    """Mock elevenlabs SDK to return canned per-segment alignments.

    Each call to ``convert_with_timestamps`` pops one alignment dict
    from ``fake_alignments`` so we can simulate two segments with
    distinct char-time ranges (both starting at t=0 in their own
    native frame — the offsetting logic is what we're testing).
    """
    fake_root = types.ModuleType("elevenlabs")
    fake_client_mod = types.ModuleType("elevenlabs.client")

    class _FakeVoiceSettings:
        def __init__(self, **kw):
            self.kw = kw

    class _FakeAlignment:
        def __init__(self, chars, starts, ends):
            self.characters = chars
            self.character_start_times_seconds = starts
            self.character_end_times_seconds = ends

    class _FakeResp:
        def __init__(self, audio_b64, alignment):
            self.audio_base_64 = audio_b64
            self.alignment = alignment
            self.normalized_alignment = alignment

    class _FakeTTS:
        def __init__(self, api_key):
            self._api_key = api_key

        def convert_with_timestamps(self, *, voice_id, model_id, text,
                                    output_format, voice_settings):
            data = fake_alignments.pop(0)
            synth_calls.append({"voice_id": voice_id, "text": text})
            audio = base64.b64encode(_fake_pcm_bytes(11025)).decode()
            align = _FakeAlignment(
                data["characters"],
                data["character_start_times_seconds"],
                data["character_end_times_seconds"],
            )
            return _FakeResp(audio, align)

    class _FakeElevenLabs:
        def __init__(self, api_key):
            self.text_to_speech = _FakeTTS(api_key)

    fake_root.VoiceSettings = _FakeVoiceSettings
    fake_client_mod.ElevenLabs = _FakeElevenLabs
    sys.modules["elevenlabs"] = fake_root
    sys.modules["elevenlabs.client"] = fake_client_mod


def test_dialog_mode_offsets_segment_2_after_segment_1(tmp_path, monkeypatch):
    from config import settings
    from core.tts_service import TTSService

    # Two segments, each with its OWN native-time alignment starting at 0.
    # After concatenation seg 2's words must shift forward by seg 1's
    # native duration.
    seg1_chars = list("hi")     # "hi" → 0.0..0.1, 0.1..0.2
    seg1_starts = [0.0, 0.1]
    seg1_ends   = [0.1, 0.2]
    seg2_chars = list("bye")    # "bye" → 0.0..0.1, 0.1..0.2, 0.2..0.3
    seg2_starts = [0.0, 0.1, 0.2]
    seg2_ends   = [0.1, 0.2, 0.3]

    fake_alignments = [
        {"characters": seg1_chars, "character_start_times_seconds": seg1_starts, "character_end_times_seconds": seg1_ends},
        {"characters": seg2_chars, "character_start_times_seconds": seg2_starts, "character_end_times_seconds": seg2_ends},
    ]
    synth_calls: list = []
    _install_fake_eleven_dialog(synth_calls, fake_alignments)

    # Bypass the MP3 decode (fake "audio" is already PCM-like silence).
    monkeypatch.setattr(
        "core.tts_service._mp3_to_pcm",
        lambda mp3_bytes, sample_rate=22050: mp3_bytes,
    )

    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", True)
    monkeypatch.setattr(settings, "ELEVENLABS_DIALOG_VOICE_A", "voice_A")
    monkeypatch.setattr(settings, "ELEVENLABS_DIALOG_VOICE_B", "voice_B")
    monkeypatch.setattr(settings, "AUDIO_SPEED", 1.0)  # disable speed scaling for math clarity

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    out = svc._elevenlabs("[A]: hi [B]: bye", video_id=4242)
    assert Path(out).exists()
    assert len(synth_calls) == 2
    assert synth_calls[0]["voice_id"] == "voice_A"
    assert synth_calls[1]["voice_id"] == "voice_B"

    sidecar = Path(out).with_suffix(".words.json")
    assert sidecar.exists(), "dialog-mode TTS must emit sidecar JSON"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    words = data["words"]
    assert [w["word"] for w in words] == ["hi", "bye"]
    # seg 1 word "hi" → 0.0..0.2 in native time
    # seg 1 native duration = 11025 samples / 22050 Hz = 0.5s
    # seg 2 word "bye" must therefore start at 0.5 (cum_secs offset)
    assert words[0]["start"] == pytest.approx(0.0)
    assert words[0]["end"]   == pytest.approx(0.2)
    assert words[1]["start"] == pytest.approx(0.5, rel=0.01)
    assert words[1]["end"]   == pytest.approx(0.8, rel=0.01)


def test_dialog_mode_creates_valid_wav_with_concatenated_audio(tmp_path, monkeypatch):
    from config import settings
    from core.tts_service import TTSService

    fake_alignments = [
        {"characters": list("a"),  "character_start_times_seconds": [0.0], "character_end_times_seconds": [0.1]},
        {"characters": list("b"),  "character_start_times_seconds": [0.0], "character_end_times_seconds": [0.1]},
        {"characters": list("c"),  "character_start_times_seconds": [0.0], "character_end_times_seconds": [0.1]},
    ]
    synth_calls: list = []
    _install_fake_eleven_dialog(synth_calls, fake_alignments)
    monkeypatch.setattr(
        "core.tts_service._mp3_to_pcm",
        lambda mp3_bytes, sample_rate=22050: mp3_bytes,
    )
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", True)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    out = svc._elevenlabs("[A]: a [B]: b [A]: c", video_id=5555)
    with wave.open(out, "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        # Three segments × 11025 frames each = 33075 frames concatenated.
        assert wf.getnframes() == 33075
