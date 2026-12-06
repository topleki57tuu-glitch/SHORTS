"""
Per-scene cut SFX (whoosh / pop on every scene boundary).

Top-tier Shorts channels place a short transient on every visual cut.
The ear locks onto the rhythm and the brain perceives faster pacing
even when underlying scene durations are unchanged → 5-12pp retention
lift in our internal A/B history.

We already place SFX on numeric *words* (see `video_composer._compose`)
and one impact SFX at t=0 for the hook. This module fills the gap in
between: every scene boundary (except t=0, which the intro SFX already
covers) gets a short randomised transient at reduced volume.

Pure helper — no moviepy/asset imports at module load. The caller
provides `AudioFileClip`, `afx`, and the sfx file list.
"""
from __future__ import annotations

import random
from pathlib import Path

from core.logger import logger


# Hard min between two SFX hits — prevents stacking on rapid_cut micro-cuts
# (those are sub-scene shots; cut SFX is for *scene* boundaries only).
MIN_GAP_S = 0.6
# Max length we clip an SFX file to. Whooshes are usually 200-600ms; this
# cap keeps audio from muddying voice if someone drops a 5s sting in.
MAX_SFX_LEN_S = 0.7


def boundaries_from_durations(durs: list[float]) -> list[float]:
    """Convert scene durations to cumulative boundary timestamps.

    Returns timestamps where each *new* scene begins. We deliberately
    skip t=0 (intro SFX owns that moment) and the final boundary
    (which equals total duration → nothing to play through).
    """
    if not durs:
        return []
    out: list[float] = []
    t = 0.0
    for d in durs[:-1]:  # drop trailing boundary
        t += float(d)
        if t > 0:
            out.append(round(t, 3))
    return out


def place_at_boundaries(
    boundaries: list[float],
    sfx_files: list[Path],
    *,
    AudioFileClip,
    afx,
    volume: float = 0.30,
    rng: random.Random | None = None,
    min_gap_s: float = MIN_GAP_S,
    max_clip_len_s: float = MAX_SFX_LEN_S,
) -> list:
    """Build a list of placed AudioFileClip instances, one per boundary.

    Args:
        boundaries: scene-start timestamps (seconds, excludes t=0).
        sfx_files: pool to sample from.
        AudioFileClip / afx: moviepy.editor.AudioFileClip and
                             moviepy.audio.fx.all (passed in to keep this
                             module import-light).
        volume: 0..1 — slightly under digit-word SFX so cuts feel
                supportive rather than dominating.
        rng: seedable Random for reproducible builds.
        min_gap_s: drop boundary if too close to previous (sub-scene cut).
        max_clip_len_s: trim SFX to this max length.

    Fail-soft — any individual SFX failure is logged at debug and the
    remaining boundaries continue to be processed. Returns whatever was
    successfully scheduled.
    """
    if not boundaries or not sfx_files:
        return []
    rng = rng or random.Random()
    out: list = []
    last_t = -10.0
    placed = 0
    for ts in sorted(set(boundaries)):
        if ts - last_t < min_gap_s:
            continue
        try:
            pick = rng.choice(sfx_files)
            clip = AudioFileClip(str(pick))
            dur = min(float(clip.duration or 0.0), max_clip_len_s)
            if dur <= 0:
                continue
            clip = clip.subclip(0, dur).fx(afx.volumex, volume).set_start(ts)
            out.append(clip)
            placed += 1
            last_t = ts
        except Exception as e:
            logger.debug(f"cut_sfx: failed @{ts:.2f}s ({e})")
    if placed:
        logger.info(
            f"cut_sfx: placed {placed}/{len(boundaries)} boundary SFX "
            f"(vol={volume:.2f}, gap≥{min_gap_s}s)"
        )
    return out
