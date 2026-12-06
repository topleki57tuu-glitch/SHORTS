"""Tests for core.kinetic_captions — accent-word animation parameters.

Covers:
  - compute_kinetic_params for every supported tag.
  - Scale-pop decays from peak back to 1.0 within pop_dur.
  - Bounce starts lifted (dy < 0) and returns to 0 after bounce_duration_s.
  - Wiggle oscillates and decays.
  - Color-pulse stays within ±pulse_range.
  - "plain" tag is a pure no-op.
  - classify_word delegates to keyword_palette and has fallback heuristics.
  - apply_color_mult clamps RGB and preserves alpha.
  - ass_scale_override returns the right ASS escape.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from core import kinetic_captions as kc


# ─────────────────────── compute_kinetic_params ────────────────────────────

def test_plain_tag_is_noop():
    """plain → scale=1, dx=dy=0, color_mult=1 — caller can short-circuit."""
    p = kc.compute_kinetic_params(tag="plain", t_local=0.0)
    assert p.scale == 1.0
    assert p.dx == 0.0
    assert p.dy == 0.0
    assert p.color_mult == 1.0


def test_empty_tag_is_noop():
    p = kc.compute_kinetic_params(tag="", t_local=0.5)
    assert p.scale == 1.0 and p.dy == 0.0


def test_scale_pop_peaks_early_then_decays():
    """At t=0 scale should be near peak; at t > pop_dur it must be 1.0."""
    p_start = kc.compute_kinetic_params(tag="emphasis", t_local=0.0)
    p_mid   = kc.compute_kinetic_params(tag="emphasis", t_local=0.10)
    p_end   = kc.compute_kinetic_params(tag="emphasis", t_local=0.30)
    assert p_start.scale > 1.0,  "must start above neutral"
    assert p_end.scale == 1.0,   "must return to neutral after pop_dur"
    # Mid-pop falls between extremes (elastic envelope is decreasing).
    assert p_mid.scale <= p_start.scale


def test_bounce_lifts_then_settles():
    """dy must be negative (upward) early, zero after bounce_duration_s."""
    p0  = kc.compute_kinetic_params(tag="emphasis", t_local=0.0)
    p_mid = kc.compute_kinetic_params(tag="emphasis", t_local=0.05)
    p_late = kc.compute_kinetic_params(tag="emphasis", t_local=0.5)
    assert p0.dy <= 0.0
    # Bounce envelope decays: |dy_mid| should be ≤ |dy_start|.
    assert abs(p_mid.dy) <= abs(p0.dy) + 1e-6
    assert p_late.dy == 0.0


def test_wiggle_only_on_warning_oscillates_and_decays():
    """warning-tag has horizontal wiggle; non-warning tags don't."""
    p_warn  = kc.compute_kinetic_params(tag="warning", t_local=0.05)
    p_other = kc.compute_kinetic_params(tag="win",     t_local=0.05)
    assert abs(p_warn.dx) > 0.0
    assert p_other.dx == 0.0

    # Decay: amplitude at t=1.5 should be much smaller than at t=0.05.
    early = abs(kc.compute_kinetic_params(tag="warning", t_local=0.05).dx)
    late  = abs(kc.compute_kinetic_params(tag="warning", t_local=1.5).dx)
    assert late < early


def test_color_pulse_only_on_win_within_range():
    """win-tag pulses color_mult within ±pulse_range; other tags don't."""
    pr = kc.PULSE_RANGE
    p_win = kc.compute_kinetic_params(tag="win", t_local=0.05)
    p_warn = kc.compute_kinetic_params(tag="warning", t_local=0.05)
    assert 1.0 - pr - 1e-6 <= p_win.color_mult <= 1.0 + pr + 1e-6
    assert p_warn.color_mult == 1.0

    # Oscillation: at some t the value should differ from 1.0 by > 1%.
    samples = [
        kc.compute_kinetic_params(tag="win", t_local=t / 30).color_mult
        for t in range(30)
    ]
    assert max(samples) > 1.01 and min(samples) < 0.99


def test_number_tag_gets_scale_and_bounce_no_pulse():
    """number-words pop + bounce, do not pulse or wiggle."""
    p = kc.compute_kinetic_params(tag="number", t_local=0.0)
    assert p.scale > 1.0
    assert p.dy <= 0.0
    assert p.dx == 0.0
    assert p.color_mult == 1.0


def test_proper_tag_gets_scale_only():
    """proper-noun tag pops scale but is not in BOUNCE/WIGGLE/PULSE sets."""
    p = kc.compute_kinetic_params(tag="proper", t_local=0.0)
    assert p.scale > 1.0
    assert p.dy == 0.0  # not in BOUNCE_TAGS
    assert p.dx == 0.0
    assert p.color_mult == 1.0


def test_unknown_tag_is_safe_noop():
    """Unknown tag should not crash — returns neutral params."""
    p = kc.compute_kinetic_params(tag="something-weird", t_local=0.1)
    assert (p.scale, p.dx, p.dy, p.color_mult) == (1.0, 0.0, 0.0, 1.0)


# ─────────────────────── apply_color_mult ──────────────────────────────────

def test_apply_color_mult_preserves_alpha():
    out = kc.apply_color_mult((100, 150, 200, 255), 1.5)
    assert out[3] == 255, "alpha channel must NOT be scaled"
    assert out[0] == 150 and out[1] == 225


def test_apply_color_mult_clamps_to_255():
    out = kc.apply_color_mult((200, 200, 200, 128), 2.0)
    assert all(0 <= c <= 255 for c in out[:3])
    assert out[0] == 255  # saturated


def test_apply_color_mult_unity_is_identity():
    src = (10, 20, 30, 128)
    out = kc.apply_color_mult(src, 1.0)
    assert out == src, "mult ≈ 1.0 must short-circuit to input"


# ─────────────────────── classify_word ─────────────────────────────────────

def test_classify_word_delegates_to_keyword_palette():
    """If keyword_palette.classify is available it must be the source of truth."""
    with patch("core.keyword_palette.classify", return_value="warning") as m:
        result = kc.classify_word("disaster", kw_lists={"warning": ["disaster"]})
    m.assert_called_once()
    assert result == "warning"


def test_classify_word_fallback_detects_number():
    """When keyword_palette is unavailable (ImportError), heuristics kick in."""
    with patch.dict("sys.modules", {"core.keyword_palette": None}):
        # Reload-style: force ImportError inside the function.
        import importlib
        importlib.reload(kc)  # ensure no cached binding
        # Patch the import inside classify_word by intercepting builtins.
        import builtins
        real_import = builtins.__import__

        def _no_kp(name, *a, **k):
            if name == "core.keyword_palette" or name.endswith("keyword_palette"):
                raise ImportError("simulated")
            return real_import(name, *a, **k)

        with patch.object(builtins, "__import__", _no_kp):
            assert kc.classify_word("2024") == "number"
            assert kc.classify_word("ALERT") == "emphasis"
            assert kc.classify_word("hello") == "plain"
            assert kc.classify_word("") == "plain"


# ─────────────────────── ass_scale_override ────────────────────────────────

def test_ass_override_for_pop_tag():
    out = kc.ass_scale_override("warning")
    pct = int(kc.SCALE_POP_FACTOR * 100)
    assert out == f"\\fscx{pct}\\fscy{pct}"


def test_ass_override_for_plain_is_empty():
    assert kc.ass_scale_override("plain") == ""
    assert kc.ass_scale_override("") == ""
    assert kc.ass_scale_override("unknown") == ""


# ─────────────────────── easing functions (sanity) ─────────────────────────

def test_ease_out_bounce_clamped():
    """Bounce envelope is monotonically non-increasing on [0, 1] and ≥ 0."""
    vals = [kc._ease_out_bounce(t / 10) for t in range(11)]
    assert vals[0] == 1.0
    assert vals[-1] == 0.0
    for a, b in zip(vals, vals[1:]):
        assert b <= a + 1e-9


def test_ease_out_elastic_starts_high_ends_zero():
    assert kc._ease_out_elastic(0.0) >= 0.99
    assert kc._ease_out_elastic(1.0) == 0.0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
