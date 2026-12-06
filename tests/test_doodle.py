"""Unit tests for core.doodle."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import doodle  # noqa: E402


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


def _w(word, start, dur=0.4):
    return {"word": word, "start": start, "end": start + dur}


def test_render_doodle_circle_progress_zero_is_empty():
    f = doodle.render_doodle_frame(
        kind="circle", width=80, height=120, progress=0.0,
    )
    assert f.shape == (120, 80, 4)
    assert int(f[..., 3].max()) == 0


def test_render_doodle_circle_progress_one_paints():
    f = doodle.render_doodle_frame(
        kind="circle", width=120, height=200, progress=1.0,
    )
    assert int(f[..., 3].max()) > 0
    # Red channel should dominate.
    assert int(f[..., 0].max()) > int(f[..., 1].max())


def test_render_doodle_arrow_paints():
    f = doodle.render_doodle_frame(
        kind="arrow", width=120, height=200, progress=1.0,
    )
    assert int(f[..., 3].max()) > 0


def test_render_doodle_underline_paints():
    f = doodle.render_doodle_frame(
        kind="underline", width=120, height=200, progress=1.0,
    )
    assert int(f[..., 3].max()) > 0


def test_find_cue_seconds_matches_phrase():
    script = "Сегодня обрати внимание на этот баг и потом посмотри сюда."
    words = [_w(w, i * 0.3) for i, w in enumerate(
        "Сегодня обрати внимание на этот баг и потом посмотри сюда".split()
    )]
    seconds = doodle.find_cue_seconds(script, words, max_cues=3)
    assert len(seconds) >= 2
    assert seconds[0] >= 0.0


def test_find_cue_seconds_no_match():
    seconds = doodle.find_cue_seconds(
        "обычный текст без подсказок", [_w("обычный", 0.0)],
    )
    assert seconds == []


def test_build_overlays_no_cues_returns_empty():
    out = doodle.build_overlays(
        ImageClip=_StubClip, width=120, height=200, duration_s=20.0,
        script="нет совпадений", words=[_w("нет", 0.0)],
    )
    assert out == []


def test_build_overlays_emits_clips():
    script = "Сейчас обрати внимание на этот пример."
    words = [_w(w, i * 0.3) for i, w in enumerate(
        "Сейчас обрати внимание на этот пример".split()
    )]
    out = doodle.build_overlays(
        ImageClip=_StubClip, width=120, height=200, duration_s=20.0,
        script=script, words=words,
    )
    assert len(out) >= 4  # 4 reveal frames + 1 hold (or scaled if late)
