"""
SFX Overlay — звуковой дизайн на визуальные события (Sound Design / Audio Anchors).

Топ-каналы (Hormozi, Ali Abdaal) синхронизируют звуки с каждым визуальным
событием: pop при появлении дудла, whoosh при смене кадра, glitch-sound при
flash-прерывании, клавиатурный tap при typewriter-тексте.

Этот модуль собирает таймстампы из всех overlay-систем и добавляет
соответствующие AudioFileClip в список audio_layers ДО сборки CompositeAudioClip.

Архитектура:
  - Pure-helper: MoviePy-объекты (AudioFileClip, afx) передаются снаружи,
    чтобы модуль оставался лёгким для import и тестирования.
  - Fail-soft: каждый источник событий обёрнут в try/except — провал одного
    не блокирует остальные.
  - Контроль громкости: SFX не заглушает TTS (ограничение 0.25–0.40).

Маппинг событий → SFX (берёт файлы из assets/sfx/):
  doodle    → pop.mp3 / pop_*.mp3
  text_reveal → keyboard_tap.mp3 / keyboard_*.mp3
  pattern_interrupt (glitch) → glitch.mp3
  pattern_interrupt (flash)  → whoosh.mp3 (ближайший к переходу)
  code_animation  → keyboard_tap.mp3

Если нужный файл отсутствует — модуль берёт любой доступный из пула.
"""
from __future__ import annotations

import random
import re
from pathlib import Path
from typing import TYPE_CHECKING

from core.logger import logger

if TYPE_CHECKING:
    pass  # AudioFileClip / afx переданы как аргументы, не импортируются здесь.


# ─── Пороги громкости ────────────────────────────────────────────────────────
_VOL_POP       = 0.32   # дудл-поп — заметный, но не режущий
_VOL_KEYBOARD  = 0.20   # тихий клик клавиатуры — атмосферный
_VOL_GLITCH    = 0.38   # глитч — чуть громче, нужен "удар"
_VOL_WHOOSH    = 0.28   # вуш при флэш-прерывании
_VOL_RISER     = 0.30   # нарастающий riser — фоновый, но ощутимый
_VOL_IMPACT    = 0.42   # sub-bass impact — самый громкий SFX, ударный

# Минимальный зазор между двумя SFX одного типа, секунды.
_MIN_GAP_S     = 0.5
# Минимальный зазор между парами riser+impact (не чаще 1 раз в 8 с).
_MIN_RISER_GAP_S = 8.0
# Максимальная длина одного SFX-клипа (обрезаем, если файл длиннее).
_MAX_CLIP_S    = 0.90
# Riser может быть длиннее обычного SFX (до 2.5 с подъёма).
_MAX_RISER_S   = 2.50


# ─── Вспомогательные функции ─────────────────────────────────────────────────

def _pick(
    pool: list[Path],
    pattern: str | None = None,
    rng: random.Random | None = None,
    *,
    strict: bool = False,
) -> Path | None:
    """Выбрать файл из pool, предпочитая совпадение по pattern (подстрока имени).

    Если ``strict=True`` и совпадения по pattern не найдено — возвращает None
    вместо случайного файла. Это предотвращает ситуацию, когда, например,
    pop-событие проигрывает whoosh из-за отсутствия pop-файла в библиотеке.
    """
    rng = rng or random.Random()
    if not pool:
        return None
    if pattern:
        preferred = [p for p in pool if pattern in p.name.lower()]
        if preferred:
            return rng.choice(preferred)
        if strict:
            return None
    return rng.choice(pool)


def _make_clip(path: Path, start_s: float, volume: float, AudioFileClip, afx):
    """Создать короткий AudioFileClip с нужной громкостью и таймингом."""
    clip = AudioFileClip(str(path))
    dur = min(float(clip.duration or 0.0), _MAX_CLIP_S)
    if dur <= 0:
        return None
    return clip.subclip(0, dur).fx(afx.volumex, volume).set_start(start_s)


def _make_riser_clip(path: Path, start_s: float, volume: float, AudioFileClip, afx):
    """Создать riser-клип (до 2.5 с, длиннее обычного SFX)."""
    clip = AudioFileClip(str(path))
    dur = min(float(clip.duration or 0.0), _MAX_RISER_S)
    if dur <= 0:
        return None
    return clip.subclip(0, dur).fx(afx.volumex, volume).set_start(start_s)


def _dedupe(seconds: list[float], min_gap: float = _MIN_GAP_S) -> list[float]:
    """Убрать таймстампы, стоящие слишком близко друг к другу."""
    out: list[float] = []
    last = -999.0
    for t in sorted(seconds):
        if t - last >= min_gap:
            out.append(t)
            last = t
    return out


# ─── Коллекторы таймстампов ──────────────────────────────────────────────────

def _collect_doodle_seconds(script: str, words: list[dict]) -> list[float]:
    """Секунды появления дудлов (attention-cue phrases)."""
    try:
        from core.doodle import find_cue_seconds
        return find_cue_seconds(script, words)
    except Exception as e:
        logger.debug(f"sfx_overlay: doodle timestamps unavailable ({e})")
        return []


def _collect_text_reveal_seconds(script: str, words: list[dict]) -> list[float]:
    """
    Секунды старта typewriter-анимации (Big Claim фразы).

    Используем публичный API ``text_reveal.find_claim_seconds`` который
    возвращает ``list[tuple[float, str]]`` — берём только таймстамп.
    На любой ошибке валимся на упрощённый детектор по маркерам.
    """
    try:
        from core.text_reveal import find_claim_seconds
        pairs = find_claim_seconds(script, words)
        return [float(t) for t, _claim in pairs]
    except Exception as e:
        logger.debug(
            f"sfx_overlay: find_claim_seconds unavailable, "
            f"using fallback ({e})"
        )
        return _fallback_reveal_seconds(script, words)


_CLAIM_MARKERS_SIMPLE = (
    "правда в том", "запомни", "вот что", "оказывается",
    "на самом деле", "именно поэтому", "дело в том",
    "the truth is", "wait —", "i'll tell you",
)


def _fallback_reveal_seconds(script: str, words: list[dict]) -> list[float]:
    """Упрощённый детектор без импорта text_reveal."""
    if not script or not words:
        return []
    script_low = script.lower()
    results: list[float] = []
    seen_t: set[float] = set()

    for marker in _CLAIM_MARKERS_SIMPLE:
        idx = script_low.find(marker)
        if idx < 0:
            continue
        # Находим ближайшее слово после позиции маркера в скрипте.
        # Строим плоский текст из слов для сопоставления позиций.
        char_count = 0
        for w in words:
            word_text = (w.get("word") or "").strip()
            if not word_text:
                continue
            if char_count >= idx:
                try:
                    t = round(float(w.get("start", 0.0)), 2)
                    if t not in seen_t:
                        results.append(t)
                        seen_t.add(t)
                except Exception:
                    pass
                break
            char_count += len(word_text) + 1  # +1 для пробела
        if len(results) >= 2:
            break
    return results


def _collect_interrupt_seconds(duration_s: float) -> list[tuple[float, str]]:
    """
    Секунды и стили pattern-interrupt (glitch / flash).
    Возвращает список (timestamp, style).
    """
    try:
        from core.pattern_interrupt import pick_interrupt_seconds
        from core.retention_curve import _load_cache
        try:
            cache = _load_cache()
            zones = list((cache.get("zones") or {}).get("common_zones") or [])
        except Exception:
            zones = []
        from config import settings as _s
        grid_s = None
        if getattr(_s, "PATTERN_INTERRUPT_TIME_GRID_ENABLED", True):
            grid_s = float(getattr(_s, "PATTERN_INTERRUPT_GRID_S", 4.5))
        seconds = pick_interrupt_seconds(
            zones, video_duration_s=duration_s, grid_spacing_s=grid_s
        )
        styles = ["glitch", "flash"]
        return [(t, styles[i % 2]) for i, t in enumerate(seconds)]
    except Exception as e:
        logger.debug(f"sfx_overlay: interrupt timestamps unavailable ({e})")
        return []


def _collect_riser_impact_seconds(
    script: str, words: list[dict], duration_s: float,
) -> list[float]:
    """Detect key moments (cliffhangers, pauses, dramatic reveals) where
    a riser→impact pair would heighten tension.

    Heuristic: sentences ending with "…", "—", or cliffhanger markers
    ("но", "однако", "and then", "but here's") right before a payoff.
    Returns the timestamp of the PAYOFF word (the impact lands there;
    the riser is placed ~2 s before).
    """
    if not script or not words:
        return []

    _CLIFF_MARKERS = (
        "но вот", "однако", "и тут", "а потом", "внимание",
        "but here", "and then", "wait", "plot twist",
        "the catch", "here's the thing",
    )

    script_low = script.lower()
    results: list[float] = []
    seen: set[float] = set()

    # Strategy 1: cliffhanger markers in script.
    for marker in _CLIFF_MARKERS:
        pos = 0
        while True:
            idx = script_low.find(marker, pos)
            if idx < 0:
                break
            pos = idx + len(marker)
            # Find the word timestamp AFTER the marker.
            char_count = 0
            for w in words:
                wt = (w.get("word") or "").strip()
                if not wt:
                    continue
                if char_count >= idx + len(marker):
                    try:
                        t = round(float(w.get("start", 0.0)), 2)
                        if t > 1.5 and t < duration_s - 1.0 and t not in seen:
                            results.append(t)
                            seen.add(t)
                    except Exception:
                        pass
                    break
                char_count += len(wt) + 1

    # Strategy 2: ellipsis / dash pauses in script.
    import re as _re
    for m in _re.finditer(r'[…—–]+', script):
        pause_pos = m.end()
        char_count = 0
        for w in words:
            wt = (w.get("word") or "").strip()
            if not wt:
                continue
            if char_count >= pause_pos:
                try:
                    t = round(float(w.get("start", 0.0)), 2)
                    if t > 1.5 and t < duration_s - 1.0 and t not in seen:
                        results.append(t)
                        seen.add(t)
                except Exception:
                    pass
                break
            char_count += len(wt) + 1

    return sorted(results)


# ─── Главная функция ─────────────────────────────────────────────────────────

def build_sfx_audio_clips(
    *,
    script: str,
    words: list[dict] | None,
    duration_s: float,
    sfx_dir: Path,
    AudioFileClip,
    afx,
    rng: random.Random | None = None,
    enabled: bool = True,
) -> list:
    """
    Собрать список AudioFileClip для всех visual-triggered SFX событий.

    Аргументы:
        script:        текст сценария (для детекции дудлов и big claims).
        words:         список word-timestamp dict'ов от TTS.
        duration_s:    продолжительность видео в секундах.
        sfx_dir:       Path к папке assets/sfx/.
        AudioFileClip: moviepy.editor.AudioFileClip (передаётся снаружи).
        afx:           moviepy.audio.fx.all (передаётся снаружи).
        rng:           опциональный seeded Random для воспроизводимости.
        enabled:       глобальный флаг отключения (из config.OVERLAY_SFX_ENABLED).

    Возвращает:
        Список moviepy AudioClip объектов для добавления в audio_layers.
        При любой ошибке возвращает [] (fail-soft).
    """
    if not enabled:
        return []

    rng = rng or random.Random()
    words = words or []

    # Собираем пул SFX файлов
    sfx_pool: list[Path] = []
    if sfx_dir.exists():
        sfx_pool = [
            f for f in sfx_dir.iterdir()
            if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")
        ]
    if not sfx_pool:
        logger.debug("sfx_overlay: SFX pool empty — overlay SFX skipped")
        return []

    clips = []
    events_placed = 0

    # ── 1. Дудлы → pop.mp3 ──────────────────────────────────────────────────
    try:
        doodle_ts = _collect_doodle_seconds(script, words)
        skipped = 0
        for t in _dedupe(doodle_ts):
            if t >= duration_s:
                continue
            p = _pick(sfx_pool, pattern="pop", rng=rng, strict=True)
            if p is None:
                skipped += 1
                continue
            c = _make_clip(p, t, _VOL_POP, AudioFileClip, afx)
            if c:
                clips.append(c)
                events_placed += 1
        if doodle_ts:
            logger.debug(
                f"sfx_overlay: doodle pop → {len(doodle_ts)} events "
                f"(skipped {skipped}: no matching SFX)"
            )
    except Exception as e:
        logger.debug(f"sfx_overlay: doodle SFX failed ({e})")

    # ── 2. Text Reveal → keyboard_tap.mp3 ───────────────────────────────────
    try:
        reveal_ts = _collect_text_reveal_seconds(script, words)
        skipped = 0
        for t in _dedupe(reveal_ts):
            if t >= duration_s:
                continue
            # Strict: предпочитаем "keyboard", потом "tap"; иначе пропуск.
            p = (_pick(sfx_pool, pattern="keyboard", rng=rng, strict=True)
                 or _pick(sfx_pool, pattern="tap", rng=rng, strict=True))
            if p is None:
                skipped += 1
                continue
            c = _make_clip(p, t, _VOL_KEYBOARD, AudioFileClip, afx)
            if c:
                clips.append(c)
                events_placed += 1
        if reveal_ts:
            logger.debug(
                f"sfx_overlay: text_reveal keyboard → {len(reveal_ts)} events "
                f"(skipped {skipped}: no matching SFX)"
            )
    except Exception as e:
        logger.debug(f"sfx_overlay: text_reveal SFX failed ({e})")

    # ── 3. Pattern Interrupt → glitch.mp3 / whoosh.mp3 ──────────────────────
    try:
        interrupts = _collect_interrupt_seconds(duration_s)
        skipped = 0
        for t, style in interrupts:
            if t >= duration_s:
                continue
            if style == "glitch":
                p = _pick(sfx_pool, pattern="glitch", rng=rng, strict=True)
                vol = _VOL_GLITCH
            else:
                p = _pick(sfx_pool, pattern="whoosh", rng=rng, strict=True)
                vol = _VOL_WHOOSH
            if p is None:
                skipped += 1
                continue
            c = _make_clip(p, t, vol, AudioFileClip, afx)
            if c:
                clips.append(c)
                events_placed += 1
        if interrupts:
            logger.debug(
                f"sfx_overlay: pattern_interrupt SFX → {len(interrupts)} events "
                f"(skipped {skipped}: no matching SFX)"
            )
    except Exception as e:
        logger.debug(f"sfx_overlay: interrupt SFX failed ({e})")

    # ── 4. Riser + Impact (tension → release) ────────────────────────────────
    try:
        riser_ts = _collect_riser_impact_seconds(script, words, duration_s)
        riser_placed = 0
        last_riser = -999.0
        for impact_t in riser_ts:
            if impact_t >= duration_s:
                continue
            if impact_t - last_riser < _MIN_RISER_GAP_S:
                continue
            # Riser starts ~2 s before the impact moment.
            riser_start = max(0.0, impact_t - 2.0)
            # Place riser SFX.
            p_riser = _pick(sfx_pool, pattern="riser", rng=rng, strict=True)
            if p_riser:
                rc = _make_riser_clip(p_riser, riser_start, _VOL_RISER,
                                     AudioFileClip, afx)
                if rc:
                    clips.append(rc)
                    riser_placed += 1
            # Place impact SFX right at the key moment.
            p_impact = _pick(sfx_pool, pattern="impact", rng=rng, strict=True)
            if p_impact:
                ic = _make_clip(p_impact, impact_t, _VOL_IMPACT,
                                AudioFileClip, afx)
                if ic:
                    clips.append(ic)
                    riser_placed += 1
            last_riser = impact_t
            events_placed += riser_placed
        if riser_ts:
            logger.debug(
                f"sfx_overlay: riser+impact → {len(riser_ts)} candidates, "
                f"{riser_placed} clips placed"
            )
    except Exception as e:
        logger.debug(f"sfx_overlay: riser+impact SFX failed ({e})")

    if events_placed:
        logger.info(
            f"sfx_overlay: placed {events_placed} overlay-triggered SFX "
            f"(doodle/reveal/interrupt/riser+impact)"
        )
    return clips
