"""Tests for core.sfx_overlay — overlay-triggered SFX placement.

Covers two recently-fixed bugs:
  - Bug #1: _find_reveal_timestamps didn't exist; ImportError silently
    swallowed → text_reveal SFX never placed. Fixed by using the public
    find_claim_seconds API.
  - Bug #2: when SFX pool lacks pattern-matching files (e.g. only whoosh
    available, no pop), random fallback played the wrong sound. Fixed by
    introducing strict=True so events without matching SFX are skipped.
"""
from __future__ import annotations

import random
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core import sfx_overlay


# ─────────────────────── Stubs for moviepy ─────────────────────────────────

class _FakeAudioClip:
    """Minimal moviepy AudioFileClip stand-in."""

    def __init__(self, path):
        self.path = str(path)
        self.duration = 0.5
        self.volume = 1.0
        self.start = 0.0

    def subclip(self, a, b):
        c = _FakeAudioClip(self.path)
        c.duration = b - a
        return c

    def fx(self, fn, vol):
        self.volume = vol
        return self

    def set_start(self, t):
        self.start = float(t)
        return self


class _FakeAfx:
    @staticmethod
    def volumex(clip, vol):
        return vol  # not actually called — _FakeAudioClip.fx handles it


# ─────────────────────── _pick: strict mode ────────────────────────────────

def test_pick_strict_returns_none_when_pattern_missing(tmp_path):
    """strict=True must NOT fall back to a random file when no match."""
    p1 = tmp_path / "whoosh_a.mp3"
    p2 = tmp_path / "whoosh_b.mp3"
    p1.touch(); p2.touch()
    pool = [p1, p2]

    # strict: no "pop" anywhere → None.
    result = sfx_overlay._pick(pool, pattern="pop", rng=random.Random(0),
                               strict=True)
    assert result is None, "strict mode must refuse to substitute"


def test_pick_strict_returns_match_when_present(tmp_path):
    p1 = tmp_path / "pop_a.mp3"
    p2 = tmp_path / "whoosh.mp3"
    p1.touch(); p2.touch()
    pool = [p1, p2]

    result = sfx_overlay._pick(pool, pattern="pop", rng=random.Random(0),
                               strict=True)
    assert result == p1


def test_pick_nonstrict_falls_back_to_random(tmp_path):
    """Default (non-strict) keeps backward-compatible random fallback."""
    p1 = tmp_path / "whoosh.mp3"
    p1.touch()
    pool = [p1]

    result = sfx_overlay._pick(pool, pattern="pop", rng=random.Random(0))
    assert result == p1, "non-strict mode falls back to random pool member"


# ─────────────────────── text_reveal via public API ────────────────────────

def test_collect_text_reveal_uses_find_claim_seconds():
    """Bug #1 regression: must call find_claim_seconds (not the deleted
    _find_reveal_timestamps) and unpack the (float, str) tuples."""
    fake_pairs = [(2.5, "the truth is"), (8.1, "вот что")]

    with patch("core.text_reveal.find_claim_seconds",
               return_value=fake_pairs) as m:
        result = sfx_overlay._collect_text_reveal_seconds(
            "any script", [{"word": "x", "start": 0.0, "end": 0.1}]
        )

    m.assert_called_once()
    assert result == [2.5, 8.1], "must extract float timestamps from tuples"


def test_collect_text_reveal_falls_back_on_error():
    """If find_claim_seconds raises, fall back to marker-based detector
    (not silently return [] as the buggy version did)."""
    words = [
        {"word": "правда", "start": 1.0, "end": 1.4},
        {"word": "в",      "start": 1.4, "end": 1.5},
        {"word": "том",    "start": 1.5, "end": 1.9},
        {"word": "что",    "start": 2.0, "end": 2.3},
    ]
    script = "правда в том что Python быстрый"

    with patch("core.text_reveal.find_claim_seconds",
               side_effect=RuntimeError("boom")):
        result = sfx_overlay._collect_text_reveal_seconds(script, words)

    # Fallback finds "правда в том" marker and returns a timestamp.
    assert result, "fallback should produce at least one timestamp"
    assert all(isinstance(t, float) for t in result)


# ─────────────────────── end-to-end build_sfx_audio_clips ──────────────────

def test_build_skips_events_when_no_matching_sfx(tmp_path):
    """Bug #2 regression: pool with only whoosh-files must NOT substitute
    them for pop/keyboard/glitch events. Such events should be skipped."""
    # Pool with only whooshes (mirrors current assets/sfx/ on disk).
    (tmp_path / "whoosh_a.mp3").write_bytes(b"\x00" * 100)
    (tmp_path / "whoosh_b.mp3").write_bytes(b"\x00" * 100)

    # Fake several doodle / reveal / glitch events.
    with patch.object(sfx_overlay, "_collect_doodle_seconds",
                      return_value=[1.0, 3.0]), \
         patch.object(sfx_overlay, "_collect_text_reveal_seconds",
                      return_value=[5.0]), \
         patch.object(sfx_overlay, "_collect_interrupt_seconds",
                      return_value=[(7.0, "glitch"), (12.0, "flash")]):
        clips = sfx_overlay.build_sfx_audio_clips(
            script="x",
            words=[],
            duration_s=20.0,
            sfx_dir=tmp_path,
            AudioFileClip=_FakeAudioClip,
            afx=_FakeAfx,
            rng=random.Random(42),
        )

    # Only the "flash" event matches the whoosh pattern; everything else
    # must be skipped because strict=True and no matching SFX exists.
    starts = sorted(round(c.start, 2) for c in clips)
    assert starts == [12.0], (
        f"only the whoosh-matching flash event at 12.0s should fire; "
        f"got {starts}"
    )


def test_build_places_correctly_with_complete_pool(tmp_path):
    """When the pool has files for every event type, all events fire."""
    (tmp_path / "pop_a.mp3").write_bytes(b"\x00" * 100)
    (tmp_path / "keyboard_tap.mp3").write_bytes(b"\x00" * 100)
    (tmp_path / "glitch.mp3").write_bytes(b"\x00" * 100)
    (tmp_path / "whoosh.mp3").write_bytes(b"\x00" * 100)

    with patch.object(sfx_overlay, "_collect_doodle_seconds",
                      return_value=[1.0]), \
         patch.object(sfx_overlay, "_collect_text_reveal_seconds",
                      return_value=[5.0]), \
         patch.object(sfx_overlay, "_collect_interrupt_seconds",
                      return_value=[(7.0, "glitch"), (12.0, "flash")]):
        clips = sfx_overlay.build_sfx_audio_clips(
            script="x",
            words=[],
            duration_s=20.0,
            sfx_dir=tmp_path,
            AudioFileClip=_FakeAudioClip,
            afx=_FakeAfx,
            rng=random.Random(42),
        )

    starts = sorted(round(c.start, 2) for c in clips)
    assert starts == [1.0, 5.0, 7.0, 12.0]
    # Verify the right SFX file matches the right event type.
    by_start = {round(c.start, 2): Path(c.path).name for c in clips}
    assert "pop" in by_start[1.0]
    assert "keyboard" in by_start[5.0] or "tap" in by_start[5.0]
    assert "glitch" in by_start[7.0]
    assert "whoosh" in by_start[12.0]


def test_build_returns_empty_when_disabled(tmp_path):
    """enabled=False short-circuits before any file I/O."""
    clips = sfx_overlay.build_sfx_audio_clips(
        script="x", words=[], duration_s=10.0,
        sfx_dir=tmp_path, AudioFileClip=_FakeAudioClip,
        afx=_FakeAfx, enabled=False,
    )
    assert clips == []


def test_build_returns_empty_when_pool_empty(tmp_path):
    """Missing assets/sfx/ → graceful skip, no exceptions."""
    clips = sfx_overlay.build_sfx_audio_clips(
        script="x", words=[], duration_s=10.0,
        sfx_dir=tmp_path,  # empty dir
        AudioFileClip=_FakeAudioClip, afx=_FakeAfx,
    )
    assert clips == []


def test_build_drops_events_past_duration(tmp_path):
    """Events beyond duration_s must not be placed (would clip out anyway)."""
    (tmp_path / "pop.mp3").write_bytes(b"\x00" * 100)

    with patch.object(sfx_overlay, "_collect_doodle_seconds",
                      return_value=[1.0, 25.0]), \
         patch.object(sfx_overlay, "_collect_text_reveal_seconds",
                      return_value=[]), \
         patch.object(sfx_overlay, "_collect_interrupt_seconds",
                      return_value=[]):
        clips = sfx_overlay.build_sfx_audio_clips(
            script="x", words=[], duration_s=20.0,
            sfx_dir=tmp_path,
            AudioFileClip=_FakeAudioClip, afx=_FakeAfx,
            rng=random.Random(0),
        )

    starts = [round(c.start, 2) for c in clips]
    assert starts == [1.0], "event at 25s must be dropped (duration=20)"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
