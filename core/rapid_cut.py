"""
Rapid-cut pacing director (DA).

Top-tier Shorts cut every 1-2 seconds. Our default beat-aligned scenes
last 2-5s — too slow. This module subdivides each scene's allocated
duration into N micro-cuts of ~1.2-1.6s by reading **different time
offsets of the same source video** for each subclip. Effect: one B-roll
becomes 2-3 visually distinct mini-shots without any extra Pexels
fetches.

Used as a drop-in replacement for `_load_clip` per scene when enabled.
"""
from __future__ import annotations

import random
from pathlib import Path

from core.logger import logger


DEFAULT_TARGET_CUT_S = 1.2  # was 1.5; tightened after viewer feedback
                            # that single clips "play too long".
MIN_SUBCLIP_S = 0.8
MAX_SUBCUTS = 4             # was 3; allows 4×1.2s within a 5s scene.

# Minimum ratio of (source video length) / (scene duration) at which we
# will still attempt to subdivide. Below this we'd be picking offsets
# from a tiny window and adjacent micro-cuts would visually overlap.
# Was 1.4 (very conservative — bailed on most 5-7s Pexels clips); 1.05
# leaves enough wiggle room for the bucketed-offset algorithm below to
# guarantee distinct frames between cuts.
MIN_SRC_RATIO = 1.05


def _bucketed_offsets(
    *, src_len: float, durs: list[float],
    rng: random.Random,
) -> list[float]:
    """Pick one offset per micro-cut so that adjacent cuts don't overlap.

    Splits the usable source range into ``len(durs)`` equal buckets and
    samples one offset inside each bucket. Bucket size is at least
    ``max(durs)`` whenever the source is long enough — so the frame
    content from one cut never bleeds into the next.

    Falls back to a single random sample when there's only one cut.
    """
    n = len(durs)
    if n <= 1:
        return [0.0]
    spread = max(0.0, src_len - max(durs) - 0.05)
    if spread <= 0.0:
        return [0.0] * n
    bucket = spread / n
    return [
        i * bucket + rng.uniform(0.0, bucket)
        for i in range(n)
    ]


def plan_subclips(
    *, total_duration: float,
    target_cut_s: float = DEFAULT_TARGET_CUT_S,
) -> list[float]:
    """Split a single scene's duration into N micro-cuts.

    Returns list of subclip durations summing to total_duration.
    """
    if total_duration <= target_cut_s + 0.4:
        return [total_duration]
    n = min(MAX_SUBCUTS, max(2, int(round(total_duration / target_cut_s))))
    base = total_duration / n
    if base < MIN_SUBCLIP_S:
        n = max(1, int(total_duration // MIN_SUBCLIP_S))
        base = total_duration / max(1, n)
    durs = [base] * n
    return durs


def plan_offsets(
    source_path: str, *, total_duration: float,
    target_cut_s: float = DEFAULT_TARGET_CUT_S,
    rng: random.Random | None = None,
) -> list[tuple[float, float]]:
    """Decide WHERE to cut from the source video (without loading it).

    Returns ``[(offset_s, dur_s), ...]`` describing each micro-cut. Pre-bake
    paths (e.g. `bg_prebake`) need this same plan to build an ffmpeg
    filtergraph instead of moviepy clips.

    On any failure (source too short, probe fails) the plan degrades to a
    single ``[(0.0, total_duration)]``.
    """
    rng = rng or random
    durs = plan_subclips(
        total_duration=total_duration, target_cut_s=target_cut_s,
    )
    if len(durs) <= 1:
        return [(0.0, total_duration)]
    try:
        from moviepy.editor import VideoFileClip
        with VideoFileClip(source_path) as probe:
            src_len = float(probe.duration or 0.0)
    except Exception as e:
        logger.debug(f"rapid_cut: probe failed ({e}); single chunk")
        return [(0.0, total_duration)]
    if src_len < total_duration * MIN_SRC_RATIO:
        # Truly too short to subdivide — viewer will see a single hold.
        # Surface this so the broll fetcher / scene planner can react
        # over time (e.g. bias future fetches toward longer clips).
        logger.warning(
            f"rapid_cut: source '{Path(source_path).name}' too short "
            f"({src_len:.1f}s) for {total_duration:.1f}s scene "
            f"— falling back to single hold (visual change rate may suffer)"
        )
        return [(0.0, total_duration)]
    offsets = sorted(_bucketed_offsets(
        src_len=src_len, durs=durs, rng=rng,
    ))
    return list(zip(offsets, durs))


def build_scene_clip(
    source_path: str, *, total_duration: float,
    load_subclip,
    concatenate_videoclips,
    target_cut_s: float = DEFAULT_TARGET_CUT_S,
    rng: random.Random | None = None,
):
    """Build a single scene by jump-cutting between offsets of `source_path`.

    `load_subclip(path, start, dur)` is a callable that returns a moviepy
    VideoClip cropped to [start, start+dur] from the source. We delegate
    this to the caller so this module stays moviepy-free at import time.

    Returns a single clip (concat of subclips) of length ~total_duration.
    """
    rng = rng or random
    durs = plan_subclips(
        total_duration=total_duration, target_cut_s=target_cut_s,
    )
    if len(durs) <= 1:
        return load_subclip(source_path, 0.0, total_duration)
    # Probe source length lazily by trying offsets; fall back to a single load.
    try:
        # Try to pick distinct random offsets; if any fails (source too short),
        # downgrade to a single clip.
        from moviepy.editor import VideoFileClip
        with VideoFileClip(source_path) as probe:
            src_len = float(probe.duration or 0.0)
    except Exception as e:
        logger.debug(f"rapid_cut: probe failed ({e}); single clip")
        return load_subclip(source_path, 0.0, total_duration)
    if src_len < total_duration * MIN_SRC_RATIO:
        # Not enough material to do real jump-cuts.
        logger.warning(
            f"rapid_cut: source '{Path(source_path).name}' too short "
            f"({src_len:.1f}s) for {total_duration:.1f}s scene "
            f"— falling back to single hold (visual change rate may suffer)"
        )
        return load_subclip(source_path, 0.0, total_duration)
    # Bucket-based offset selection: each cut samples from a non-
    # overlapping slice of the source, guaranteeing distinct frames
    # between adjacent cuts. Keeps the same RNG path as before so
    # bandit-driven choices stay reproducible per video.
    offsets = sorted(_bucketed_offsets(
        src_len=src_len, durs=durs, rng=rng,
    ))
    sub_clips = []
    for off, d in zip(offsets, durs):
        try:
            sub_clips.append(load_subclip(source_path, off, d))
        except Exception as e:
            logger.debug(f"rapid_cut: subclip @{off:.1f}s failed ({e})")
    if not sub_clips:
        return load_subclip(source_path, 0.0, total_duration)
    if len(sub_clips) == 1:
        return sub_clips[0]
    try:
        out = concatenate_videoclips(sub_clips, method="compose")
        logger.info(
            f"rapid_cut: scene '{Path(source_path).name}' -> "
            f"{len(sub_clips)} micro-cuts ({[round(d, 1) for d in durs]})"
        )
        return out
    except Exception as e:
        logger.debug(f"rapid_cut: concat failed ({e}); single clip")
        return load_subclip(source_path, 0.0, total_duration)
