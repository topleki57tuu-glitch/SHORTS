"""Regression test: citation pill must clear the karaoke subtitle band.

The bottom 22% of the frame is reserved for karaoke subtitles. After the
2026-05 overlap-fix, the citation pill renders in the upper third and
its bounding box must not intrude into the subtitle band.
"""
import numpy as np

from core.citation_overlay import render_citation_frame


WIDTH, HEIGHT = 1080, 1920
# Karaoke band starts at y ≈ HEIGHT - SUBTITLE_BOTTOM_OFFSET (=380).
SUBTITLE_BAND_TOP = HEIGHT - 380 - 200  # +200 px safety for tall multi-line.


def test_citation_pill_does_not_intrude_subtitle_band():
    frame = render_citation_frame("Habr · Шесть техник промптинга",
                                   width=WIDTH, height=HEIGHT)
    assert frame.shape == (HEIGHT, WIDTH, 4)
    # Find rows with any non-zero alpha (where the pill is drawn).
    alpha = frame[:, :, 3]
    rows_with_pill = np.where(alpha.any(axis=1))[0]
    assert rows_with_pill.size > 0, "pill drew nothing"
    pill_bottom = int(rows_with_pill.max())
    assert pill_bottom < SUBTITLE_BAND_TOP, (
        f"pill bottom y={pill_bottom} intrudes into subtitle band "
        f"(starts at {SUBTITLE_BAND_TOP})"
    )


def test_citation_pill_in_upper_third():
    frame = render_citation_frame("Wikipedia", width=WIDTH, height=HEIGHT)
    alpha = frame[:, :, 3]
    rows = np.where(alpha.any(axis=1))[0]
    assert rows.min() < HEIGHT * 0.30, "pill should sit in the upper third"
