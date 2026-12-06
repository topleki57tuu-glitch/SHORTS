"""
Kinetic Captions — анимационные эффекты для акцентных слов в субтитрах.

Топ-каналы (Hormozi, Ali Abdaal, MrBeast) делают субтитры «живыми»:
ключевые слова масштабируются, подпрыгивают, трясутся. Это добавляет
энергию к статичному TikTok-стилю «3 слова в окне» и поднимает retention.

Эффекты:
  - SCALE_POP:  ключевое слово рисуется на 20–30% крупнее (font-size boost).
  - BOUNCE:     слово «подпрыгивает» вверх при появлении (ease-out, ~0.15с).
  - WIGGLE:     «warning»-слова дрожат по X на ±3px с частотой ~8Hz.
  - COLOR_PULSE: яркость цвета осциллирует (110% → 90% → 110%) на «win»-словах.

Интеграция:
  Модуль НЕ заменяет PIL-рендерер. Вместо этого экспортирует 2 функции:
    - `compute_kinetic_params(word, tag, t_local)` → dict с dx, dy, scale, color_mult
    - `apply_to_ass_line(word, tag, t_local)` → ASS override string

  `video_composer._render_karaoke_window()` вызывает compute_kinetic_params
  и применяет dx/dy/scale к позиции и размеру шрифта при отрисовке.

Архитектура:
  - Чистая математика, без moviepy/PIL зависимостей.
  - Все параметры через config.py.
  - Fail-soft: при ошибке возвращает нейтральные значения (scale=1, dx=0, dy=0).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from core.logger import logger


# ─── Параметры эффектов ───────────────────────────────────────────────────────

# Scale-pop: насколько увеличить акцентное слово
SCALE_POP_FACTOR = 1.25          # 25% больше обычного
SCALE_POP_TAGS = frozenset({"warning", "win", "number", "emphasis", "proper"})

# Bounce: подпрыгивание вверх при появлении
BOUNCE_HEIGHT_PX = 18            # максимальный подъём (пиксели)
BOUNCE_DURATION_S = 0.18         # длительность анимации
BOUNCE_TAGS = frozenset({"warning", "win", "number", "emphasis"})

# Wiggle: горизонтальное дрожание для «опасных» слов
WIGGLE_AMP_PX = 3.0             # амплитуда (пиксели)
WIGGLE_FREQ_HZ = 8.0            # частота
WIGGLE_TAGS = frozenset({"warning"})

# Color pulse: пульсация яркости для «позитивных» слов
PULSE_RANGE = 0.15              # ±15% яркости
PULSE_FREQ_HZ = 3.0             # мягкое мерцание
PULSE_TAGS = frozenset({"win"})


# ─── Результат вычислений ─────────────────────────────────────────────────────

@dataclass
class KineticParams:
    """Параметры анимации для одного слова в одном кадре."""
    scale: float = 1.0       # множитель font-size (1.25 = 25% больше)
    dx: float = 0.0          # смещение по X (пиксели)
    dy: float = 0.0          # смещение по Y (пиксели, отрицательное = вверх)
    color_mult: float = 1.0  # множитель яркости RGB каналов


# ─── Easing-функции ───────────────────────────────────────────────────────────

def _ease_out_bounce(t: float) -> float:
    """Ease-out bounce: быстрый подъём, мягкое приземление.

    t ∈ [0, 1] → y ∈ [0, 1] (1 = пик, 0 = покой).
    Используем квадратичный ease-out: y = 1 - (2t-1)^2 для t∈[0,0.5],
    затем плавный возврат.
    """
    t = max(0.0, min(1.0, t))
    # Простой ease-out: пик в начале, спадает к 0.
    return max(0.0, 1.0 - t ** 1.8)


def _ease_out_elastic(t: float) -> float:
    """Мягкий elastic ease-out для scale-pop.

    Начинает с увеличенного масштаба, «пружинит» к 1.0.
    t ∈ [0, 1] → y ∈ [0, 1] (1 = максимальное отклонение от нормы).
    """
    t = max(0.0, min(1.0, t))
    if t >= 1.0:
        return 0.0
    # Затухающий синус
    return math.exp(-4.0 * t) * abs(math.cos(math.pi * 2.0 * t))


# ─── Главный калькулятор ──────────────────────────────────────────────────────

def compute_kinetic_params(
    *,
    tag: str,
    t_local: float,
    word_duration: float = 0.4,
    scale_pop_factor: float = SCALE_POP_FACTOR,
    bounce_height_px: float = BOUNCE_HEIGHT_PX,
    bounce_duration_s: float = BOUNCE_DURATION_S,
    wiggle_amp_px: float = WIGGLE_AMP_PX,
    wiggle_freq_hz: float = WIGGLE_FREQ_HZ,
    pulse_range: float = PULSE_RANGE,
    pulse_freq_hz: float = PULSE_FREQ_HZ,
) -> KineticParams:
    """Вычислить анимационные параметры для слова.

    Args:
        tag:           семантический тег из keyword_palette.classify()
                       ("warning", "win", "number", "emphasis", "proper", "plain").
        t_local:       время с момента, когда слово стало активным (секунды).
                       0.0 = только что появилось.
        word_duration:  длительность показа слова (секунды).
        *_factor/px/hz: переопределяемые параметры эффектов.

    Returns:
        KineticParams с рассчитанными dx, dy, scale, color_mult.
    """
    params = KineticParams()

    if not tag or tag == "plain":
        return params

    t = max(0.0, float(t_local))

    # 1) SCALE POP — «пружинящее» увеличение при появлении
    if tag in SCALE_POP_TAGS and scale_pop_factor > 1.001:
        # Быстрый elastic: за 0.25с масштаб падает с scale_pop → 1.0
        pop_dur = min(0.25, word_duration * 0.6)
        if t < pop_dur and pop_dur > 0:
            progress = t / pop_dur
            overshoot = _ease_out_elastic(progress)
            params.scale = 1.0 + (scale_pop_factor - 1.0) * overshoot
        else:
            params.scale = 1.0

    # 2) BOUNCE — подпрыгивание вверх
    if tag in BOUNCE_TAGS and bounce_height_px > 0.5:
        if t < bounce_duration_s and bounce_duration_s > 0:
            progress = t / bounce_duration_s
            lift = _ease_out_bounce(progress)
            params.dy = -bounce_height_px * lift  # отрицательное = вверх

    # 3) WIGGLE — горизонтальное дрожание (только warning-слова)
    if tag in WIGGLE_TAGS and wiggle_amp_px > 0.1:
        # Затухающий синус на всю длительность слова
        decay = math.exp(-2.5 * t)  # затухание за ~1с
        params.dx = wiggle_amp_px * math.sin(2 * math.pi * wiggle_freq_hz * t) * decay

    # 4) COLOR PULSE — пульсация яркости (только win-слова)
    if tag in PULSE_TAGS and pulse_range > 0.01:
        osc = math.sin(2 * math.pi * pulse_freq_hz * t)
        params.color_mult = 1.0 + pulse_range * osc

    return params


def apply_color_mult(
    rgba: tuple[int, ...],
    mult: float,
) -> tuple[int, ...]:
    """Применить color_mult к RGBA tuple.

    Зажимает каждый канал в [0, 255]. Alpha не трогает.
    """
    if abs(mult - 1.0) < 0.005:
        return rgba
    result = []
    for i, ch in enumerate(rgba):
        if i == 3:  # alpha
            result.append(ch)
        else:
            result.append(max(0, min(255, int(ch * mult))))
    return tuple(result)


# ─── Классификатор (мост к keyword_palette) ───────────────────────────────────

def classify_word(word: str, *, kw_lists: dict | None = None) -> str:
    """Классифицировать слово для kinetic-эффектов.

    Делегирует в keyword_palette.classify() если доступен,
    иначе использует упрощённую эвристику.
    """
    try:
        from core.keyword_palette import classify as _kp_classify
        return _kp_classify(word, lists=kw_lists)
    except ImportError:
        pass

    # Fallback-эвристика
    if not word:
        return "plain"
    w = word.strip().rstrip(".,!?;:")
    if not w:
        return "plain"
    if any(ch.isdigit() for ch in w):
        return "number"
    letters = [c for c in w if c.isalpha()]
    if len(letters) >= 3 and all(c == c.upper() for c in letters):
        return "emphasis"
    return "plain"


# ─── ASS override helper (для karaoke_ass.py) ────────────────────────────────

def ass_scale_override(tag: str) -> str:
    """Вернуть ASS override string для scale-pop эффекта.

    ASS не поддерживает анимацию per-character в real-time,
    но мы можем сделать статическое увеличение через \\fscx\\fscy.
    Bounce/wiggle невозможны в ASS — это только для PIL-рендерера.
    """
    if tag not in SCALE_POP_TAGS:
        return ""
    pct = int(SCALE_POP_FACTOR * 100)
    return f"\\fscx{pct}\\fscy{pct}"
