"""Unit tests for core.text_reveal."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import text_reveal as tr  # noqa: E402


class _StubClip:
    def __init__(self, frame):
        self.frame = frame
        self.start = 0.0
        self.duration = 0.0

    def set_start(self, t):
        self.start = t
        return self

    def set_duration(self, d):
        self.duration = d
        return self

    def crossfadeout(self, _): return self


def _w(word, start, dur=0.35):
    return {"word": word, "start": start, "end": start + dur}


def _words_from(script: str) -> list[dict]:
    """Build a synthetic word-timing list with 0.4s per word."""
    out = []
    t = 0.0
    for tok in script.split():
        clean = tok.strip(".,!?:;—–-")
        if not clean:
            continue
        out.append({"word": clean, "start": t, "end": t + 0.35})
        t += 0.4
    return out


# --- Regression: detector silently produced 0 reveals on video_67. ---

def test_detector_fires_on_expanded_russian_marker_okazyvaetsya():
    """``оказывается`` is one of the most common RU explainer cues —
    the original CLAIM_MARKERS list missed it."""
    script = "Локальные модели быстрее. Оказывается это не всегда так."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1
    assert any("оказывается" in c.lower() for _, c in out)


def test_detector_fires_on_na_samom_dele():
    script = "Все думают облачные дороже. На самом деле всё наоборот."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1
    assert any("на самом деле" in c.lower() for _, c in out)


def test_detector_fires_on_year_claim_without_caps():
    """Regression for video_67: ``в 2023 году исследования показали``
    had no all-caps word but is clearly a claim — numeric heuristic
    must now catch it independently."""
    script = "Облачные модели быстрее. В 2023 году исследования показали что разрыв растёт."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1
    assert any("2023" in c for _, c in out)


def test_detector_fires_on_percentage_claim():
    script = "Локальные приватнее. Но облачные на 40% быстрее в среднем."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1
    assert any("40%" in c.replace(" ", "") or "40 %" in c for _, c in out)


def test_detector_fires_on_n_times_comparison():
    script = "Локальные сложно настроить. Облачные в 5 раз быстрее с коробки."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1
    assert any("5 раз" in c for _, c in out)


def test_detector_fires_on_english_turns_out():
    script = "Most people think local wins. Turns out cloud is actually faster on RTX 4090."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1


def test_detector_legacy_caps_plus_digit_still_works():
    """The original ALL-CAPS+digit heuristic must keep firing —
    don't regress on the old style of scripts."""
    script = "Слушай внимательно. БОЛЕЕ 87 ПРОЦЕНТОВ пользователей не знают этого."
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) >= 1


def test_detector_respects_max_reveals_cap():
    """Even with many candidate sentences, the cap holds so the
    reveal doesn't fire on every beat and become noise."""
    script = (
        "Оказывается это работает. На самом деле всё проще. "
        "Дело в том что данные критичны. Главное помнить про backup. "
        "Никто не говорит про latency. Турns out cloud wins."
    )
    out = tr.find_claim_seconds(script, _words_from(script))
    assert len(out) <= tr.MAX_REVEALS_PER_VIDEO


def test_detector_no_false_positive_on_neutral_sentence():
    """Make sure the expanded set doesn't snowball into firing on
    every sentence — neutral narration must stay below threshold."""
    script = (
        "Сегодня поговорим про базы данных. SQL это запросы. "
        "PostgreSQL популярна в продакшене. Всё."
    )
    out = tr.find_claim_seconds(script, _words_from(script))
    assert out == []


def test_render_zero_chars_is_transparent():
    f = tr.render_reveal_frame(
        "ПРИВЕТ", n_chars=0, width=80, height=160,
    )
    assert f.shape == (160, 80, 4)
    assert int(f[..., 3].max()) == 0


def test_render_full_text_paints():
    f = tr.render_reveal_frame(
        "TEST", n_chars=4, width=200, height=400,
    )
    assert int(f[..., 3].max()) > 0


def test_render_glitch_paints_red_tail():
    f = tr.render_reveal_frame(
        "TEST", n_chars=3, width=200, height=400, glitch_active=True, seed=1,
    )
    # Glitch active char turns red — so red channel max should be high.
    assert int(f[..., 0].max()) > 100


def test_find_claim_seconds_marker_phrase():
    script = "Это вступление. Правда в том, что 87% людей ошибаются."
    words = [_w(w, i * 0.3) for i, w in enumerate(
        "Это вступление Правда в том что 87 людей ошибаются".split()
    )]
    out = tr.find_claim_seconds(script, words)
    assert len(out) >= 1
    t, claim_text = out[0]
    assert t > 0
    assert "том" in claim_text.lower() or "правда" in claim_text.lower()


def test_find_claim_seconds_allcaps_and_digit():
    script = "ВСЕ ошибаются в 2017 году."
    words = [_w(w, i * 0.3) for i, w in enumerate(
        "ВСЕ ошибаются в 2017 году".split()
    )]
    out = tr.find_claim_seconds(script, words)
    # ALL-CAPS + digit heuristic should match.
    assert len(out) >= 1


def test_find_claim_seconds_no_match():
    script = "обычный текст без триггеров"
    words = [_w(w, i * 0.3) for i, w in enumerate("обычный текст".split())]
    out = tr.find_claim_seconds(script, words)
    assert out == []


def test_build_overlays_returns_empty_without_words():
    out = tr.build_overlays(
        ImageClip=_StubClip, width=80, height=160, duration_s=20.0,
        script="правда в том что 87 ВСЕХ", words=None,
    )
    assert out == []


def test_long_cyrillic_claim_stays_within_bounds():
    """Regression: a long Cyrillic factual claim used to render as a
    single line that clipped beyond the screen edges (visible in
    video_62.mp4 at t=8s — text "у GPT-3 это окно..." extended off both
    sides). The fix wraps onto up to 3 lines and shrinks to fit.

    Guard against the bug by rendering the exact phrase and asserting
    that NO non-transparent pixels land in the 20-pixel margin on the
    left or right edges.
    """
    W, H = 1080, 1920
    phrase = (
        "у GPT-3 это окно составляет около 2000 токенов, "
        "а у GPT-4 — 128 000."
    )
    f = tr.render_reveal_frame(phrase, n_chars=len(phrase), width=W, height=H)
    assert f.shape == (H, W, 4)
    # Sample the alpha channel near each vertical edge — must be empty.
    left_strip = f[:, :20, 3]
    right_strip = f[:, -20:, 3]
    assert int(left_strip.max()) == 0, "text clipped past left edge"
    assert int(right_strip.max()) == 0, "text clipped past right edge"


def test_render_handles_long_text_without_caret_crash():
    """The mid-reveal caret references variables declared inside the
    line-rendering loop. For texts that fully reveal in one frame the
    loop still runs; for very-short texts that don't, the caret block
    must not raise NameError.
    """
    f = tr.render_reveal_frame(
        "x" * 60, n_chars=0, width=400, height=800,
    )
    # n_chars=0 short-circuits before the loop. Caret branch is gated by
    # n_chars > 0 so this must not raise.
    assert f.shape == (800, 400, 4)


def test_build_overlays_emits_reveal_frames():
    script = "Правда в том, что 87% ВСЕХ ошибаются."
    words = [_w(w, i * 0.4) for i, w in enumerate(
        "Правда в том что 87 ВСЕХ ошибаются".split()
    )]
    out = tr.build_overlays(
        ImageClip=_StubClip, width=200, height=400,
        duration_s=20.0, script=script, words=words,
    )
    # Reveal frames + hold frame.
    assert len(out) >= tr.FRAMES_PER_REVEAL
