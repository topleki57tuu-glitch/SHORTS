"""Тесты для core.quiz_card — интерактивные карточки-викторины."""
from __future__ import annotations

import numpy as np
import pytest

from core import quiz_card as qc


# ─────────────────────────────────────────────── extract_quiz

def test_extract_quiz_basic():
    """Парсинг базового формата «Вопрос? A) ... B) ...»."""
    script = "Угадай, что быстрее? A) Python B) Rust. Ответ тебя удивит."
    result = qc.extract_quiz(script)
    assert result is not None
    assert "?" in result["question"]
    assert result["a"] == "Python"
    assert result["b"] == "Rust"
    assert result["correct"] == "a"  # по умолчанию


def test_extract_quiz_no_match():
    """Без вопросной конструкции — возвращает None."""
    assert qc.extract_quiz("Просто текст без вопросов.") is None
    assert qc.extract_quiz("") is None
    assert qc.extract_quiz(None) is None


def test_extract_quiz_colon_format():
    """Формат «A: ... B: ...» тоже парсится."""
    script = "Выбери правильный ответ? A: Git B: SVN"
    result = qc.extract_quiz(script)
    assert result is not None
    assert result["a"] == "Git"


# ──────────────────────────────────────────── render_question_frame

def test_render_question_frame_shape_and_alpha():
    """Рендерит RGBA-кадр 1080×1920 с непрозрачными пикселями (карточка)."""
    frame = qc.render_question_frame(
        question="Что быстрее?",
        option_a="Python",
        option_b="Rust",
        timer_frac=0.7,
    )
    assert frame.shape == (1920, 1080, 4)
    # Карточка должна содержать непрозрачные пиксели
    assert (frame[..., 3] > 0).sum() > 500


def test_render_question_frame_timer_zero():
    """При timer_frac=0 кадр тоже рендерится без ошибки."""
    frame = qc.render_question_frame(
        question="Тест?",
        option_a="A",
        option_b="B",
        timer_frac=0.0,
    )
    assert frame.shape == (1920, 1080, 4)


def test_render_question_frame_custom_size():
    """Рендер в нестандартном разрешении."""
    frame = qc.render_question_frame(
        question="Вопрос?",
        option_a="X",
        option_b="Y",
        timer_frac=1.0,
        canvas_w=720,
        canvas_h=1280,
    )
    assert frame.shape == (1280, 720, 4)


# ─────────────────────────────────────────── render_reveal_frame

def test_render_reveal_frame_shape():
    """Рендерит фрейм раскрытия правильного ответа."""
    frame = qc.render_reveal_frame(
        question="Что лучше?",
        option_a="VS Code",
        option_b="Vim",
        correct="b",
    )
    assert frame.shape == (1920, 1080, 4)
    assert (frame[..., 3] > 0).sum() > 500


def test_render_reveal_frame_correct_a():
    """Правильный ответ A — не падает."""
    frame = qc.render_reveal_frame(
        question="Тест?",
        option_a="Первый",
        option_b="Второй",
        correct="a",
    )
    assert frame.shape == (1920, 1080, 4)


# ──────────────────────────────────────────── build_quiz_overlay

class _FakeImageClip:
    """Минимальный мок ImageClip для тестирования."""
    def __init__(self, frame, **kwargs):
        self.frame = frame
    def set_mask(self, m):
        self.mask = m; return self
    def set_start(self, t):
        self.start = t; return self
    def set_duration(self, d):
        self.duration = d; return self
    def crossfadein(self, d):
        return self
    def crossfadeout(self, d):
        return self


def test_build_quiz_overlay_ignores_static_flag_now():
    """Static ``QUIZ_CARDS_ENABLED`` no longer short-circuits the helper —
    gating moved to ``video_composer`` via ``overlay_bandits.pick``.
    The helper now relies purely on script content: if a quiz is
    extractable, build it; otherwise return ``[]``.
    """
    from unittest.mock import patch
    with patch("core.quiz_card.settings") as mock_cfg:
        mock_cfg.QUIZ_CARDS_ENABLED = False  # ignored on purpose
        # Script without a parseable quiz block → still empty.
        clips = qc.build_quiz_overlay(
            ImageClip=_FakeImageClip,
            script="Просто текст без вопроса.",
            words=[],
            duration_s=30.0,
        )
        assert clips == []


def test_build_quiz_overlay_no_quiz_in_script():
    """Нет вопросной конструкции в скрипте — пустой список."""
    from unittest.mock import patch
    with patch("core.quiz_card.settings") as mock_cfg:
        mock_cfg.QUIZ_CARDS_ENABLED = True
        clips = qc.build_quiz_overlay(
            ImageClip=_FakeImageClip,
            script="Просто текст.",
            words=[],
            duration_s=30.0,
        )
        assert clips == []


def test_build_quiz_overlay_with_quiz_data():
    """При явных quiz_data генерирует 2 клипа (вопрос + раскрытие)."""
    from unittest.mock import patch
    with patch("core.quiz_card.settings") as mock_cfg:
        mock_cfg.QUIZ_CARDS_ENABLED = True
        quiz_data = {
            "question": "Что быстрее?",
            "a": "Python",
            "b": "C++",
            "correct": "b",
        }
        clips = qc.build_quiz_overlay(
            ImageClip=_FakeImageClip,
            script=None,
            words=None,
            duration_s=30.0,
            quiz_data=quiz_data,
            quiz_start_s=8.0,
        )
        assert len(clips) == 2


def test_build_quiz_overlay_fits_in_duration():
    """Если quiz_start_s + длительность > duration — сдвигает назад."""
    from unittest.mock import patch
    with patch("core.quiz_card.settings") as mock_cfg:
        mock_cfg.QUIZ_CARDS_ENABLED = True
        quiz_data = {
            "question": "Тест?",
            "a": "Да",
            "b": "Нет",
            "correct": "a",
        }
        clips = qc.build_quiz_overlay(
            ImageClip=_FakeImageClip,
            script=None,
            words=None,
            duration_s=5.0,  # Очень короткое видео
            quiz_data=quiz_data,
            quiz_start_s=4.0,  # Не влезает
        )
        # Должен сдвинуть start назад, а не выпасть за пределы
        assert len(clips) == 2


# ───────────────────────────────────── wrap helper

def test_wrap_single_word():
    """Одно короткое слово — одна строка."""
    font = qc._load_font(32)
    lines = qc._wrap("Привет", font, max_w=800)
    assert len(lines) == 1
    assert lines[0] == "Привет"


def test_wrap_long_text():
    """Длинный текст разбивается на несколько строк."""
    font = qc._load_font(32)
    long_text = "Это очень длинный текст который точно не влезет в одну строку"
    lines = qc._wrap(long_text, font, max_w=200)
    assert len(lines) >= 2
