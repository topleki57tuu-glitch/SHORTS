"""Tests for ElevenLabs TTS integration in core.tts_service.

Mocks the ElevenLabs SDK so tests don't hit the network. Verifies:
- Provider dispatch routes to ``_elevenlabs`` when TTS_PROVIDER=elevenlabs.
- Single-voice path uses ``ELEVENLABS_VOICE``.
- Dialog mode parses [A]/[B] markers and assigns distinct voice IDs.
- Falls back to edge-tts on SDK error (mirrors Gemini path resilience).
- Output WAV file is created and is valid mono 16-bit PCM.
"""
from __future__ import annotations

import asyncio
import sys
import types
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.tts_service import TTSService, _parse_dialog


# --- helpers ---

@pytest.fixture(autouse=True)
def _bypass_mp3_decode(monkeypatch):
    """The fake ElevenLabs SDK in these tests yields synthetic 'PCM-like'
    bytes (silence). The real _mp3_to_pcm helper would shell out to
    ffmpeg to decode MP3, which (a) requires the binary on the test
    runner and (b) doesn't make sense for synthetic test data. Identity-
    pass the bytes through so the existing assertions on WAV duration
    keep working."""
    monkeypatch.setattr(
        "core.tts_service._mp3_to_pcm",
        lambda mp3_bytes, sample_rate=22050: mp3_bytes,
    )


def _fake_pcm(n_samples: int = 22050) -> bytes:
    """Return n_samples of silence as s16le mono PCM (= 2 bytes per sample)."""
    return b"\x00\x00" * n_samples


def _install_fake_elevenlabs_module(synth_calls: list, raise_on_call: bool = False,
                                     fail_for_keys: set | None = None,
                                     fail_status: int = 401):
    """Inject a fake ``elevenlabs`` package into sys.modules.

    - ``raise_on_call``: every call raises (simulates total outage).
    - ``fail_for_keys``: set of api_key strings that should fail with a
      quota-style error; other keys succeed. Used to test failover.
    - ``fail_status``: HTTP-like status code attached to the simulated error.
    """
    fake_root = types.ModuleType("elevenlabs")
    fake_client_mod = types.ModuleType("elevenlabs.client")

    class _FakeVoiceSettings:
        def __init__(self, **kw):
            self.kw = kw

    class _FakeQuotaError(Exception):
        def __init__(self, msg, status_code):
            super().__init__(msg)
            self.status_code = status_code

    class _FakeTextToSpeech:
        def __init__(self, api_key):
            self._api_key = api_key

        def convert(self, *, voice_id, model_id, text, output_format, voice_settings):
            synth_calls.append({
                "api_key": self._api_key,
                "voice_id": voice_id,
                "model_id": model_id,
                "text": text,
                "output_format": output_format,
            })
            if raise_on_call:
                raise RuntimeError("fake ElevenLabs failure")
            if fail_for_keys and self._api_key in fail_for_keys:
                raise _FakeQuotaError(
                    f"quota_exceeded for key {self._api_key}",
                    status_code=fail_status,
                )
            return iter([_fake_pcm(11025)])

    class _FakeElevenLabs:
        last_instance = None
        def __init__(self, api_key):
            self.api_key = api_key
            self.text_to_speech = _FakeTextToSpeech(api_key)
            _FakeElevenLabs.last_instance = self

    fake_root.VoiceSettings = _FakeVoiceSettings
    fake_client_mod.ElevenLabs = _FakeElevenLabs
    sys.modules["elevenlabs"] = fake_root
    sys.modules["elevenlabs.client"] = fake_client_mod
    return _FakeElevenLabs


# --- tests ---

def test_dialog_parser_routes_to_two_voices():
    """Sanity: ``_parse_dialog`` is the splitter used by both Gemini and
    ElevenLabs paths. Verify it still returns (speaker, chunk) pairs."""
    text = "[A]: Привет. [B]: Здарова. [A]: Что нового?"
    segs = _parse_dialog(text)
    assert [s for s, _ in segs] == ["A", "B", "A"]
    assert all(chunk for _, chunk in segs)


def test_elevenlabs_single_voice_creates_valid_wav(tmp_path, monkeypatch):
    """Single-voice path: one TTS call, WAV file written with 22050Hz*speed."""
    from config import settings

    calls: list = []
    fake_cls = _install_fake_elevenlabs_module(calls)

    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)
    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    out = svc._elevenlabs("Просто моноголосный текст.", video_id=999)

    assert Path(out).exists()
    assert len(calls) == 1
    assert calls[0]["voice_id"] == settings.ELEVENLABS_VOICE
    # MP3 is the only format universally available across all ElevenLabs
    # tiers (Free included). PCM_* formats silently fall back to MP3 on
    # Free tier and corrupt the WAV header — see
    # tests/test_elevenlabs_mp3_decode.py for the regression.
    assert calls[0]["output_format"] == "mp3_44100_128"
    assert calls[0]["model_id"] == settings.ELEVENLABS_MODEL

    # WAV is well-formed: mono 16-bit, framerate scaled by AUDIO_SPEED.
    with wave.open(out, "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        expected_fr = int(22050 * float(settings.AUDIO_SPEED))
        assert wf.getframerate() == expected_fr


def test_elevenlabs_dialog_uses_distinct_voice_ids(tmp_path, monkeypatch):
    """Dialog mode: per-segment voice routing must alternate A↔B IDs."""
    from config import settings

    calls: list = []
    _install_fake_elevenlabs_module(calls)

    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", True)
    monkeypatch.setattr(settings, "ELEVENLABS_DIALOG_VOICE_A", "voice_AAA_id")
    monkeypatch.setattr(settings, "ELEVENLABS_DIALOG_VOICE_B", "voice_BBB_id")

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    text = "[A]: Первая реплика. [B]: Вторая реплика. [A]: Третья реплика."
    out = svc._elevenlabs(text, video_id=1000)

    assert Path(out).exists()
    assert len(calls) == 3, "must call ElevenLabs once per dialog segment"
    assert calls[0]["voice_id"] == "voice_AAA_id"
    assert calls[1]["voice_id"] == "voice_BBB_id"
    assert calls[2]["voice_id"] == "voice_AAA_id"
    # Each chunk's text must NOT contain the [A]/[B] markers.
    for c in calls:
        assert "[A]" not in c["text"] and "[B]" not in c["text"]


def test_elevenlabs_missing_key_raises(monkeypatch):
    """Without API key, ``_elevenlabs`` raises a clear error so the
    fallback chain kicks in."""
    from config import settings

    _install_fake_elevenlabs_module(synth_calls=[])
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")

    svc = TTSService()
    with pytest.raises(RuntimeError, match="ELEVENLABS_API_KEY"):
        svc._elevenlabs("text", video_id=1)


def test_provider_dispatch_routes_to_elevenlabs(tmp_path, monkeypatch):
    """``synthesize()`` must hit ``_elevenlabs`` when TTS_PROVIDER=elevenlabs."""
    from config import settings

    _install_fake_elevenlabs_module(synth_calls=[])
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)
    monkeypatch.setattr(settings, "TTS_PROSODY_ENABLED", False)
    # normalize_voice would call ffmpeg loudnorm — stub it out.
    monkeypatch.setattr("core.tts_service.normalize_voice", lambda p: p)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    out = asyncio.run(svc.synthesize("Тест диспатча.", video_id=1234))
    assert Path(out).exists()
    assert "1234" in str(out)


def test_elevenlabs_does_not_receive_prosody_directive(tmp_path, monkeypatch):
    """REGRESSION: prosody is a plain-English instruction Gemini understands
    as a system prompt. ElevenLabs would read it aloud AND bill ~140 chars
    of free-tier quota per call. ``synthesize()`` must strip prosody from
    the ElevenLabs path. Verify the text reaching ``_eleven_synth`` does
    NOT contain the prosody marker phrases.
    """
    from config import settings

    calls: list = []
    _install_fake_elevenlabs_module(calls)
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)
    monkeypatch.setattr(settings, "TTS_PROSODY_ENABLED", True)  # prosody ON globally
    monkeypatch.setattr("core.tts_service.normalize_voice", lambda p: p)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    user_text = "Тест без prosody overhead."
    asyncio.run(svc.synthesize(user_text, video_id=5555))

    assert len(calls) == 1
    sent = calls[0]["text"]
    # Sanity: the user's text did make it through.
    assert "Тест без prosody overhead" in sent
    # The fingerprints of the prosody directive must be absent.
    forbidden = ["Say this in", "energetic", "engaging tone", "tone:"]
    for needle in forbidden:
        assert needle not in sent, (
            f"prosody directive leaked into ElevenLabs API call (found {needle!r}) — "
            f"this would bill ~140 free-tier chars per video AND be read aloud"
        )
    # Char count sent should equal the raw user text (no inflation).
    assert len(sent) == len(user_text), (
        f"text sent to ElevenLabs ({len(sent)} chars) != raw user text "
        f"({len(user_text)} chars) — prosody overhead detected"
    )


def test_provider_dispatch_falls_back_to_edge_on_failure(tmp_path, monkeypatch):
    """If ElevenLabs raises, ``synthesize()`` falls back to edge-tts —
    same resilience guarantee as the Gemini path."""
    from config import settings

    _install_fake_elevenlabs_module(synth_calls=[], raise_on_call=True)
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)
    monkeypatch.setattr(settings, "TTS_PROSODY_ENABLED", False)
    monkeypatch.setattr("core.tts_service.normalize_voice", lambda p: p)

    edge_called = []

    async def _fake_edge(self, text, video_id):
        path = tmp_path / f"video_{video_id}.mp3"
        path.write_bytes(b"FAKE-MP3")
        edge_called.append(video_id)
        return str(path)

    monkeypatch.setattr(TTSService, "_edge", _fake_edge)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    out = asyncio.run(svc.synthesize("Будет ошибка → edge fallback.", video_id=4321))
    assert edge_called == [4321], "edge-tts fallback must run when ElevenLabs raises"
    assert Path(out).exists()


# --- multi-key failover ---

def test_eleven_keys_parses_csv(monkeypatch):
    """``_eleven_keys`` accepts comma- and semicolon-separated lists."""
    from config import settings
    from core.tts_service import _eleven_keys

    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "sk_one, sk_two ,sk_three")
    assert _eleven_keys() == ["sk_one", "sk_two", "sk_three"]
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "sk_a;sk_b,sk_c")
    assert _eleven_keys() == ["sk_a", "sk_b", "sk_c"]
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    assert _eleven_keys() == []


def test_failover_skips_exhausted_key_and_pins_winner(tmp_path, monkeypatch):
    """Key #1 returns 401 (exhausted), service must transparently retry on
    key #2, succeed, and pin the sticky pointer so video #2 starts on #2."""
    from config import settings

    calls: list = []
    _install_fake_elevenlabs_module(
        calls, fail_for_keys={"sk_dead"}, fail_status=401,
    )
    monkeypatch.setattr(
        settings, "ELEVENLABS_API_KEY", "sk_dead,sk_alive,sk_spare"
    )
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    # First video — burns through dead key, then succeeds on alive.
    out1 = svc._elevenlabs("first video", video_id=1)
    assert Path(out1).exists()
    assert [c["api_key"] for c in calls] == ["sk_dead", "sk_alive"]
    assert svc._eleven_key_idx == 1, "sticky pointer must pin to the winning key"

    # Second video — must start directly on sk_alive, no wasted call to sk_dead.
    calls.clear()
    out2 = svc._elevenlabs("second video", video_id=2)
    assert Path(out2).exists()
    assert [c["api_key"] for c in calls] == ["sk_alive"], (
        "sticky pointer should make subsequent calls skip the dead key entirely"
    )


def test_failover_all_keys_dead_raises(tmp_path, monkeypatch):
    """When every key is exhausted, ``_elevenlabs`` raises so ``synthesize()``
    can fall back to edge-tts."""
    from config import settings

    calls: list = []
    _install_fake_elevenlabs_module(
        calls, fail_for_keys={"k1", "k2", "k3"}, fail_status=429,
    )
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "k1,k2,k3")
    monkeypatch.setattr(settings, "DIALOG_TTS_ENABLED", False)

    svc = TTSService()
    monkeypatch.setattr(svc, "output_dir", tmp_path)

    with pytest.raises(RuntimeError, match="All 3 ElevenLabs keys failed"):
        svc._elevenlabs("text", video_id=99)
    # Each key must have been tried exactly once.
    assert sorted(c["api_key"] for c in calls) == ["k1", "k2", "k3"]


def test_quota_error_detector_recognizes_status_codes():
    """``_is_eleven_quota_error`` must catch the codes ElevenLabs uses for
    auth/quota issues, plus textual fallbacks for SDKs that don't expose them."""
    from core.tts_service import _is_eleven_quota_error

    class _E(Exception):
        def __init__(self, code, msg=""):
            super().__init__(msg)
            self.status_code = code

    for code in (401, 402, 403, 429):
        assert _is_eleven_quota_error(_E(code)), f"status {code} must trigger failover"
    # Non-quota statuses should NOT trigger failover by code alone.
    assert not _is_eleven_quota_error(_E(500))
    # Textual fallback for SDK errors without status_code attribute.
    assert _is_eleven_quota_error(Exception("Quota exceeded for this key"))
    assert _is_eleven_quota_error(Exception("Invalid API key"))
    assert not _is_eleven_quota_error(Exception("totally unrelated bug"))
