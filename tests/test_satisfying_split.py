"""Тесты для core.satisfying_split — разделение экрана с залипательным видео."""
from __future__ import annotations

from unittest.mock import MagicMock, patch, PropertyMock
import pytest


# ────────────────────────────────────────────────── get_satisfying_clip

def test_get_satisfying_clip_returns_none_when_no_files(tmp_path):
    """Если нет ни локальных файлов, ни API-ключа — возвращаем None."""
    with patch("core.satisfying_split.settings") as mock_cfg:
        mock_cfg.PROJECT_ROOT = tmp_path
        mock_cfg.PEXELS_API_KEY = ""

        from core.satisfying_split import get_satisfying_clip
        result = get_satisfying_clip(duration=10.0)
        assert result is None


def test_get_satisfying_clip_picks_random_local_file(tmp_path):
    """Если есть локальные mp4-файлы — выбирает один из них."""
    broll_dir = tmp_path / "assets" / "satisfying_broll"
    broll_dir.mkdir(parents=True)
    dummy = broll_dir / "test_clip.mp4"
    dummy.write_bytes(b"fake")

    mock_clip = MagicMock()
    mock_clip.w = 1080
    mock_clip.h = 960
    mock_clip.duration = 15.0
    mock_clip.without_audio.return_value = mock_clip
    mock_clip.resize.return_value = mock_clip
    mock_clip.crop.return_value = mock_clip
    mock_clip.subclip.return_value = mock_clip

    with patch("core.satisfying_split.settings") as mock_cfg, \
         patch("core.satisfying_split.VideoFileClip", return_value=mock_clip):
        mock_cfg.PROJECT_ROOT = tmp_path
        mock_cfg.PEXELS_API_KEY = ""
        mock_cfg.SPLIT_SCREEN_SATISFYING_ENABLED = True

        from core.satisfying_split import get_satisfying_clip
        result = get_satisfying_clip(duration=10.0)
        assert result is not None


# ────────────────────────────────────────── apply_satisfying_split

def test_apply_satisfying_split_disabled_returns_original():
    """Если SPLIT_SCREEN_SATISFYING_ENABLED=False — возвращает оригинал без изменений."""
    with patch("core.satisfying_split.settings") as mock_cfg:
        mock_cfg.SPLIT_SCREEN_SATISFYING_ENABLED = False

        from core.satisfying_split import apply_satisfying_split
        sentinel = MagicMock()
        result = apply_satisfying_split(sentinel, duration=10.0)
        assert result is sentinel


def test_apply_satisfying_split_fallback_on_no_clip():
    """Если get_satisfying_clip вернул None — возвращает оригинальный клип."""
    with patch("core.satisfying_split.settings") as mock_cfg, \
         patch("core.satisfying_split.get_satisfying_clip", return_value=None):
        mock_cfg.SPLIT_SCREEN_SATISFYING_ENABLED = True

        from core.satisfying_split import apply_satisfying_split
        sentinel = MagicMock()
        result = apply_satisfying_split(sentinel, duration=10.0)
        assert result is sentinel


def test_apply_satisfying_split_stacks_clips():
    """При наличии satisfying-клипа создаёт вертикальный стек."""
    mock_sat = MagicMock()
    mock_main = MagicMock()
    mock_main.h = 1920

    mock_cropped = MagicMock()
    mock_cropped.h = 960
    mock_main.crop.return_value = mock_cropped

    mock_stacked = MagicMock()

    with patch("core.satisfying_split.settings") as mock_cfg, \
         patch("core.satisfying_split.get_satisfying_clip", return_value=mock_sat), \
         patch("core.satisfying_split.clips_array", return_value=mock_stacked) as mock_arr:
        mock_cfg.SPLIT_SCREEN_SATISFYING_ENABLED = True

        from core.satisfying_split import apply_satisfying_split
        result = apply_satisfying_split(mock_main, duration=10.0)

        assert result is mock_stacked
        mock_arr.assert_called_once()
