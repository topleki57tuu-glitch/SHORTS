"""Unit tests for core.color_grade."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import color_grade as cg  # noqa: E402


def test_palette_for_neutral_when_no_inputs():
    pid, _ = cg.palette_for()
    assert pid == "neutral"


def test_palette_for_series_id_is_deterministic():
    pid1, _ = cg.palette_for(series_id="ai-tools-series")
    pid2, _ = cg.palette_for(series_id="ai-tools-series")
    assert pid1 == pid2
    assert pid1 != "neutral"


def test_palette_for_topic_keyword_routing():
    pid, _ = cg.palette_for(topic="Что такое крипто-инвестиции")
    assert pid == "cool_blue"
    pid2, _ = cg.palette_for(topic="История ретро-компьютеров 1980-х")
    assert pid2 == "monochrome_steel"


def test_palette_for_unmatched_topic_is_neutral():
    pid, _ = cg.palette_for(topic="абстрактная безфилотровая тема")
    assert pid == "neutral"


def test_grade_frame_neutral_is_noop():
    frame = np.full((10, 10, 3), 128, dtype=np.uint8)
    out = cg.grade_frame(frame, cg.PALETTES["neutral"])
    assert np.array_equal(out, frame)


def test_grade_frame_changes_pixels_for_nonneutral():
    frame = np.full((10, 10, 3), 128, dtype=np.uint8)
    out = cg.grade_frame(frame, cg.PALETTES["cool_blue"])
    assert not np.array_equal(out, frame)
    assert out.shape == frame.shape
    assert out.dtype == np.uint8


def test_grade_frame_preserves_alpha():
    frame = np.dstack([
        np.full((4, 4, 3), 64, dtype=np.uint8),
        np.full((4, 4), 200, dtype=np.uint8),
    ])
    out = cg.grade_frame(frame, cg.PALETTES["warm_amber"])
    assert out.shape == (4, 4, 4)
    assert (out[..., 3] == 200).all()


def test_make_grader_callable():
    fn = cg.make_grader(cg.PALETTES["emerald"])
    f = np.full((4, 4, 3), 100, dtype=np.uint8)
    out = fn(f)
    assert out.shape == f.shape


def test_grade_frame_clips_overflow():
    frame = np.full((4, 4, 3), 250, dtype=np.uint8)
    out = cg.grade_frame(frame, cg.PALETTES["neon_purple"])
    assert int(out.max()) <= 255
    assert int(out.min()) >= 0
