"""Regression test for karaoke ↔ voice desync.

History: a `video.set_audio(audio.fx(audio_fadeout, tail))` call AFTER
the stop-scroll prepend concat replaced the auto-shifted composite
audio with the un-shifted `audio` variable. Result: voice played
``STOP_SCROLL_DURATION_S`` (~0.4s) ahead of the karaoke layer.

This test pins the contract by reading the source of
``VideoComposer.compose`` and asserting that:

  1. Audio fade-out is applied EXACTLY ONCE — to the ``audio`` variable,
     before the ``CompositeVideoClip(layers).set_audio(audio)`` call
     and BEFORE any ``concatenate_videoclips([ss_clip, video])``.
  2. There is NO further ``video.set_audio(audio.fx(...))`` after the
     stop-scroll concat (which would re-introduce the desync).
  3. The visual ``fadeout`` fx is still present and uses the same tail.

Because we don't render a real video here, the test is a structural
guard — cheap, deterministic, and impossible to satisfy with the
buggy code path that produced the original desync.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest


COMPOSER = Path(__file__).resolve().parent.parent / "core" / "video_composer.py"


@pytest.fixture(scope="module")
def src() -> str:
    return COMPOSER.read_text(encoding="utf-8")


def _line_no(src: str, needle: str) -> int:
    """Return the 1-based line number of the first occurrence, or -1."""
    idx = src.find(needle)
    if idx < 0:
        return -1
    return src[:idx].count("\n") + 1


def test_audio_fadeout_applied_to_audio_variable(src: str):
    """We expect exactly one ``audio = audio.fx(afx.audio_fadeout, ...)``
    style assignment, replacing the un-shifted ``audio`` reference."""
    matches = re.findall(r"audio\s*=\s*audio\.fx\(\s*afx\.audio_fadeout", src)
    assert len(matches) == 1, (
        f"expected exactly 1 `audio = audio.fx(afx.audio_fadeout, ...)` "
        f"assignment (the pre-concat fade); found {len(matches)}"
    )


def test_no_post_concat_set_audio_overwrite(src: str):
    """The desync was caused by ``video.set_audio(audio.fx(audio_fadeout, ...))``
    AFTER the stop-scroll concat. That pattern must never reappear."""
    bad = re.findall(
        r"video\.set_audio\(\s*audio\.fx\(\s*afx\.audio_fadeout",
        src,
    )
    assert not bad, (
        "found a post-concat `video.set_audio(audio.fx(audio_fadeout, ...))` "
        "call — this overwrites the moviepy-auto-shifted concat audio with "
        "the un-shifted `audio` variable and re-introduces the karaoke "
        "desync regression"
    )


def test_audio_fade_runs_before_stop_scroll_concat(src: str):
    """Order matters: the fade must be applied while ``audio`` still aligns
    1:1 with the karaoke layer's word.start values, i.e. BEFORE we
    prepend a silent stop-scroll clip that shifts the visual timeline."""
    fade_line = _line_no(src, "audio = audio.fx(afx.audio_fadeout")
    concat_line = _line_no(src, 'concatenate_videoclips([ss_clip, video]')
    assert fade_line > 0, "audio fadeout assignment not found"
    assert concat_line > 0, "stop-scroll concat call not found"
    assert fade_line < concat_line, (
        f"audio fadeout (line {fade_line}) must precede the stop-scroll "
        f"concat (line {concat_line}) so the fade lands at end-of-voice "
        f"and the post-concat composite audio stays aligned with karaoke"
    )


def test_visual_fadeout_still_present(src: str):
    """The visual fade-to-black on the loop seam must remain — it's
    the audio fade we relocated, not the visual one."""
    assert "video.fx(_vfadeout" in src, (
        "visual loop-fade fx call missing; the fix accidentally removed it"
    )
    assert "_LOOP_FADE_TAIL" in src, (
        "shared fade-tail constant missing — both audio (pre-concat) and "
        "visual (post-concat) fades should reference the same length"
    )


def test_hook_trim_skips_unified_karaoke(src: str):
    """video_78 desync regression — the "Hide subtitles while hook is on
    screen" loop used to call ``c.set_start(hook_dur_used)`` on EVERY
    clip in ``sub_clips``. The unified karaoke layer returned by
    ``_build_karaoke_clips`` is a single VideoClip with ``start=0`` and
    ``duration=voice.duration`` — shifting that start by ~2.5s pushes
    every karaoke word ~2.5s late, so the word that should light up at
    composite-time t actually shows the word for t-hook_dur_used.

    This test pins the guard that detects unified clips (``start≈0`` and
    ``duration≈full duration``) and skips the trim for them. The fix
    must not be removed without an alternative occlusion strategy.
    """
    # Locate the hook-trim block (small enough to grep precisely).
    needle = "Hide chunk-subtitle clips while hook is on screen"
    assert needle in src, (
        "hook-trim block was renamed or removed; if removed, that's also "
        "fine — but make sure unified karaoke doesn't get set_start'd"
    )
    block_start = src.index(needle)
    # Take the next ~3000 chars — generous enough to cover the loop body.
    block = src[block_start:block_start + 3000]

    # The unified-clip detection must be present.
    assert "is_unified" in block, (
        "unified-karaoke detection missing in hook-trim block; without it "
        "the loop will set_start() the unified VideoClip and desync ALL "
        "karaoke words by hook_dur_used (~2.5s)"
    )
    # And the early-continue must come BEFORE the actual set_start CALL.
    # Match the code form `c.set_start(hook_dur_used)` (with the `c.` prefix)
    # so we don't accidentally match the explanatory docstring above.
    unified_idx = block.index("is_unified")
    set_start_idx = block.find("c.set_start(hook_dur_used")
    assert set_start_idx > unified_idx, (
        "`c.set_start(hook_dur_used)` appears BEFORE the unified-clip guard; "
        "the trim will execute on unified karaoke and desync words"
    )
