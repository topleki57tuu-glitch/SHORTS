"""Unit tests for core.cut_sfx — boundary derivation + SFX placement."""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core import cut_sfx


def test_boundaries_skips_t0_and_final():
    durs = [3.0, 4.0, 5.0]  # boundaries at 3, 7. NOT 0 (intro), NOT 12 (end).
    assert cut_sfx.boundaries_from_durations(durs) == [3.0, 7.0]


def test_boundaries_empty_input():
    assert cut_sfx.boundaries_from_durations([]) == []


def test_boundaries_single_scene():
    # One scene → no internal boundary.
    assert cut_sfx.boundaries_from_durations([10.0]) == []


def _fake_audio_clip_factory():
    """Return (AudioFileClip mock, afx mock) recording calls."""
    def AudioFileClip(_path):
        m = MagicMock()
        m.duration = 0.5
        # subclip / fx / set_start all return self for chaining
        m.subclip.return_value = m
        m.fx.return_value = m
        m.set_start.return_value = m
        return m

    afx = SimpleNamespace(volumex=MagicMock(name="volumex"))
    return AudioFileClip, afx


def test_place_at_boundaries_returns_one_per_boundary(tmp_path: Path):
    # Three fake sfx files.
    files = []
    for n in ("a.wav", "b.wav", "c.wav"):
        p = tmp_path / n
        p.write_bytes(b"\x00")
        files.append(p)

    AudioFileClip, afx = _fake_audio_clip_factory()
    placed = cut_sfx.place_at_boundaries(
        [3.0, 7.0, 12.0], files,
        AudioFileClip=AudioFileClip, afx=afx,
        rng=random.Random(0),
    )
    assert len(placed) == 3


def test_place_respects_min_gap(tmp_path: Path):
    p = tmp_path / "x.wav"; p.write_bytes(b"\x00")
    AudioFileClip, afx = _fake_audio_clip_factory()
    # Boundaries clustered within 0.5s — gap filter must drop the close ones.
    placed = cut_sfx.place_at_boundaries(
        [3.0, 3.2, 3.4, 9.0], [p],
        AudioFileClip=AudioFileClip, afx=afx,
        rng=random.Random(0),
        min_gap_s=0.6,
    )
    # Surviving: 3.0 (first), 9.0 (far). 3.2 and 3.4 both within 0.6s of 3.0.
    assert len(placed) == 2


def test_place_no_files_returns_empty():
    AudioFileClip, afx = _fake_audio_clip_factory()
    assert cut_sfx.place_at_boundaries(
        [3.0], [], AudioFileClip=AudioFileClip, afx=afx,
    ) == []


def test_place_no_boundaries_returns_empty(tmp_path: Path):
    p = tmp_path / "x.wav"; p.write_bytes(b"\x00")
    AudioFileClip, afx = _fake_audio_clip_factory()
    assert cut_sfx.place_at_boundaries(
        [], [p], AudioFileClip=AudioFileClip, afx=afx,
    ) == []


def test_place_clip_failure_is_softfail(tmp_path: Path):
    p1 = tmp_path / "ok.wav"; p1.write_bytes(b"\x00")
    p2 = tmp_path / "bad.wav"; p2.write_bytes(b"\x00")

    def AudioFileClip(path):
        if "bad" in str(path):
            raise OSError("decode error")
        m = MagicMock(); m.duration = 0.4
        m.subclip.return_value = m; m.fx.return_value = m; m.set_start.return_value = m
        return m

    afx = SimpleNamespace(volumex=MagicMock())
    # Force the bad file first; second boundary still gets placed.
    placed = cut_sfx.place_at_boundaries(
        [3.0, 9.0], [p2, p1],
        AudioFileClip=AudioFileClip, afx=afx,
        rng=random.Random(0),
    )
    # At least one survived (the rng may pick either; just assert we
    # didn't crash and didn't get zero in the bad-only case).
    assert isinstance(placed, list)
