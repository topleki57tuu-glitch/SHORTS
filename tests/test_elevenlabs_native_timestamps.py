"""
Regression tests for ElevenLabs native character-level timestamps:

1. ``_group_chars_to_words`` correctly aggregates char arrays into words
   (whitespace-delimited, with speed scaling).
2. ``words_sidecar_path`` produces the expected ``.words.json`` filename.
3. ``transcriber.transcribe_words`` returns sidecar contents and *does NOT*
   load Whisper when one exists.
4. ``transcriber.transcribe_words`` falls back to Whisper if the sidecar
   is missing or malformed.
"""
from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import patch

import pytest


# ---- _group_chars_to_words ----

def test_group_chars_basic():
    from core.tts_service import _group_chars_to_words

    chars = list("Hi all")
    starts = [0.00, 0.10,  0.30, 0.40, 0.50, 0.60]
    ends   = [0.10, 0.20,  0.40, 0.50, 0.60, 0.70]
    words = _group_chars_to_words(chars, starts, ends, speed=1.0)
    assert [w["word"] for w in words] == ["Hi", "all"]
    assert words[0]["start"] == pytest.approx(0.00)
    assert words[0]["end"]   == pytest.approx(0.20)
    assert words[1]["start"] == pytest.approx(0.40)
    assert words[1]["end"]   == pytest.approx(0.70)


def test_group_chars_speed_scaling():
    from core.tts_service import _group_chars_to_words

    # speed=2.0 → playback twice as fast → all timestamps halved.
    chars = list("ab cd")
    starts = [0.0, 1.0, 2.0, 3.0, 4.0]
    ends   = [1.0, 2.0, 3.0, 4.0, 5.0]
    words = _group_chars_to_words(chars, starts, ends, speed=2.0)
    assert [w["word"] for w in words] == ["ab", "cd"]
    assert words[0]["end"] == pytest.approx(1.0)   # 2.0 / 2
    assert words[1]["start"] == pytest.approx(1.5)  # 3.0 / 2
    assert words[1]["end"] == pytest.approx(2.5)   # 5.0 / 2


def test_group_chars_punctuation_stays_with_word():
    from core.tts_service import _group_chars_to_words

    chars = list("hi! bye")
    starts = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    ends   = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
    words = _group_chars_to_words(chars, starts, ends, speed=1.0)
    assert [w["word"] for w in words] == ["hi!", "bye"]


def test_group_chars_length_mismatch_raises():
    from core.tts_service import _group_chars_to_words

    with pytest.raises(ValueError):
        _group_chars_to_words(["a", "b"], [0.0], [1.0], speed=1.0)


# ---- words_sidecar_path ----

def test_sidecar_path_swaps_extension():
    from core.tts_service import words_sidecar_path

    p = Path("output/audio/video_42.wav")
    assert words_sidecar_path(p).name == "video_42.words.json"


# ---- transcriber sidecar fast-path ----

def _write_real_wav(p: Path, secs: float = 0.5) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\x00\x00" * int(22050 * secs))


def test_transcriber_uses_sidecar_and_skips_whisper(tmp_path):
    audio = tmp_path / "video_99.wav"
    _write_real_wav(audio)
    sidecar = audio.with_suffix(".words.json")
    sidecar.write_text(json.dumps({
        "source": "elevenlabs",
        "speed": 1.0,
        "words": [
            {"word": "hello", "start": 0.0, "end": 0.4},
            {"word": "world", "start": 0.5, "end": 0.9},
        ],
    }), encoding="utf-8")

    from core import transcriber

    with patch.object(transcriber, "_get_model") as mock_model:
        words = transcriber.transcribe_words(str(audio))

    mock_model.assert_not_called(), "Whisper must not load when sidecar present"
    assert [w["word"] for w in words] == ["hello", "world"]
    assert words[0]["start"] == pytest.approx(0.0)
    assert words[1]["end"]   == pytest.approx(0.9)


def test_transcriber_falls_back_to_whisper_when_no_sidecar(tmp_path):
    audio = tmp_path / "video_100.wav"
    _write_real_wav(audio)

    from core import transcriber

    fake_model = type("M", (), {})()
    fake_model.transcribe = lambda *a, **kw: ([], object())

    with patch.object(transcriber, "_get_model", return_value=fake_model) as mock_get:
        words = transcriber.transcribe_words(str(audio))

    mock_get.assert_called_once()
    assert words == []


def test_transcriber_falls_back_when_sidecar_malformed(tmp_path):
    audio = tmp_path / "video_101.wav"
    _write_real_wav(audio)
    audio.with_suffix(".words.json").write_text("not-json", encoding="utf-8")

    from core import transcriber

    fake_model = type("M", (), {})()
    fake_model.transcribe = lambda *a, **kw: ([], object())

    with patch.object(transcriber, "_get_model", return_value=fake_model):
        words = transcriber.transcribe_words(str(audio))

    assert words == []
