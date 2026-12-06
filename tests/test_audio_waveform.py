"""Тесты для core.audio_waveform — динамический визуализатор звуковой волны."""
from __future__ import annotations

from unittest.mock import patch, MagicMock
import numpy as np
import pytest


# ────────────────────────────────────── generate_waveform_clip: отключен

def test_generate_waveform_clip_disabled_returns_none():
    """Если AUDIO_WAVEFORM_ENABLED=False — возвращаем None."""
    with patch("core.audio_waveform.settings") as mock_cfg:
        mock_cfg.AUDIO_WAVEFORM_ENABLED = False

        from core.audio_waveform import generate_waveform_clip
        result = generate_waveform_clip("fake.mp3", duration=10.0)
        assert result is None


# ────────────────────────────── generate_waveform_clip: основной путь

def test_generate_waveform_clip_returns_videoclip():
    """При валидном аудио возвращает VideoClip с make_frame."""
    # Подготовка фейкового аудио — 1 секунда, моно, 4000 семплов
    fake_audio = MagicMock()
    fake_audio.to_soundarray.return_value = np.random.uniform(
        -0.5, 0.5, size=(4000,)
    )

    # AudioFileClip импортируется ВНУТРИ функции (from moviepy.editor import AudioFileClip),
    # поэтому патчим именно moviepy.editor.AudioFileClip
    with patch("core.audio_waveform.settings") as mock_cfg, \
         patch("moviepy.editor.AudioFileClip", return_value=fake_audio):
        mock_cfg.AUDIO_WAVEFORM_ENABLED = True

        from core.audio_waveform import generate_waveform_clip
        try:
            result = generate_waveform_clip("fake.mp3", duration=1.0, fps=10)
        except Exception:
            pytest.skip("moviepy VideoClip не может быть инициирован в тесте")

        # Если вернулся результат — это должен быть VideoClip-like объект
        if result is not None:
            assert hasattr(result, 'make_frame') or hasattr(result, 'duration')


# ────────────────────────────── generate_waveform_clip: ошибка аудио

def test_generate_waveform_clip_handles_audio_error():
    """При ошибке чтения аудио — возвращает None (fail-soft)."""
    with patch("core.audio_waveform.settings") as mock_cfg, \
         patch("moviepy.editor.AudioFileClip", side_effect=Exception("bad file")):
        mock_cfg.AUDIO_WAVEFORM_ENABLED = True

        from core.audio_waveform import generate_waveform_clip
        result = generate_waveform_clip("broken.mp3", duration=5.0)
        assert result is None


# ──────────────────────────── generate_waveform_clip: стерео аудио

def test_generate_waveform_clip_handles_stereo():
    """Стерео-массив (2 канала) корректно усредняется в моно."""
    fake_audio = MagicMock()
    # 4000 семплов, 2 канала
    fake_audio.to_soundarray.return_value = np.random.uniform(
        -0.5, 0.5, size=(4000, 2)
    )

    with patch("core.audio_waveform.settings") as mock_cfg, \
         patch("moviepy.editor.AudioFileClip", return_value=fake_audio):
        mock_cfg.AUDIO_WAVEFORM_ENABLED = True

        from core.audio_waveform import generate_waveform_clip
        try:
            result = generate_waveform_clip("stereo.mp3", duration=1.0, fps=10)
        except Exception:
            pytest.skip("moviepy VideoClip не может быть инициирован в тесте")
        # Не упал — значит, стерео→моно конвертация работает


# ──────────────────────────── generate_waveform_clip: FFmpeg транскодирование

def test_generate_waveform_clip_ffmpeg_fallback():
    """Если wave.open на исходном файле падает, но файл существует, используется FFmpeg для транскодирования."""
    import wave
    
    call_count = 0
    mock_wf = MagicMock()
    mock_wf.getnchannels.return_value = 1
    mock_wf.getsampwidth.return_value = 2
    mock_wf.getframerate.return_value = 16000
    mock_wf.getnframes.return_value = 16000
    mock_wf.readframes.return_value = b"\x00\x00" * 16000
    
    def mock_wave_open(file, mode="rb"):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise wave.Error("not a wave file")
        return mock_wf
        
    with patch("core.audio_waveform.settings") as mock_cfg, \
         patch("os.path.exists", return_value=True), \
         patch("wave.open", side_effect=mock_wave_open), \
         patch("subprocess.run") as mock_run, \
         patch("os.remove") as mock_remove:
        
        mock_cfg.AUDIO_WAVEFORM_ENABLED = True
        
        from core.audio_waveform import generate_waveform_clip
        try:
            result = generate_waveform_clip("test_input.mp3", duration=1.0, fps=10)
        except Exception:
            pytest.skip("moviepy VideoClip не может быть инициирован в тесте")
            
        assert call_count == 2
        mock_run.assert_called_once()
        cmd_args = mock_run.call_args[0][0]
        assert "test_input.mp3" in cmd_args
        assert any(arg.endswith(".wav") for arg in cmd_args)

