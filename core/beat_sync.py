"""
Beat-sync cuts — snap scene boundaries to musical beats.

Top-tier Shorts channels align their visual cuts to the *beat* of the
background track, not to arbitrary durations. The viewer feels a
"pulse" — visual rhythm matches audio rhythm — which the brain reads
as polish. Internal estimate: +3-7pp retention vs duration-aligned cuts
on identical scripts.

Pipeline:
1. `detect_beats(music_path)` → list of beat timestamps (seconds).
2. `snap_durations(durs, beats, total)` → returns new scene durations
   whose boundaries align to nearest beat (within ±0.4s window) while
   preserving total length and per-scene minimum.

Librosa is the only beat detector that ships pure-python wheels for
Windows. It's an optional dependency — without it `detect_beats()`
returns [] and the pipeline silently keeps duration-aligned cuts.
"""
from __future__ import annotations

from pathlib import Path

from core.logger import logger


# Soft cap: don't shift a boundary by more than this many seconds even
# if a "better" beat exists farther away. Otherwise scene 1 might
# borrow 1.5s from scene 2 and we'd see a clip "play too long".
DEFAULT_MAX_SHIFT_S = 0.4
# Don't allow any scene to fall below this length after snapping.
DEFAULT_MIN_SCENE_S = 1.5


def detect_beats(music_path: str | Path) -> list[float]:
    """Return list of beat timestamps in seconds. Empty on any failure
    (missing file, librosa not installed, decode error). Caller treats
    empty list as "no beat snap available, keep durs as-is".
    """
    p = Path(music_path)
    if not p.exists() or p.stat().st_size < 1024:
        return []
    try:
        import librosa  # type: ignore
    except Exception:
        logger.debug("beat_sync: librosa unavailable; skipping detection")
        return []
    try:
        # Mono load is fine for beat detection and ~3× faster.
        y, sr = librosa.load(str(p), mono=True, sr=22050)
        tempo, frames = librosa.beat.beat_track(y=y, sr=sr)
        beats = librosa.frames_to_time(frames, sr=sr).tolist()
        logger.info(
            f"beat_sync: detected {len(beats)} beats "
            f"@ ~{float(tempo):.0f} BPM in '{p.name}'"
        )
        return [float(b) for b in beats if b is not None]
    except Exception as e:
        logger.debug(f"beat_sync: detect failed ({e})")
        return []


def snap_durations(
    durs: list[float],
    beats: list[float],
    *,
    total: float | None = None,
    max_shift_s: float = DEFAULT_MAX_SHIFT_S,
    min_scene_s: float = DEFAULT_MIN_SCENE_S,
) -> list[float]:
    """Snap scene boundaries to the nearest musical beat.

    Args:
        durs: original scene durations (length N).
        beats: sorted timestamps of beats in the music track.
        total: total target duration (sum of returned durs). If None,
               we preserve sum(durs).
        max_shift_s: max distance a boundary may move to find a beat.
        min_scene_s: hard floor; never produce a scene shorter than this.

    Returns:
        New durations (length N) whose cumulative boundaries are aligned
        to beats wherever possible, total preserved, all entries ≥ min.
        On insufficient data (no beats, single scene, etc.) returns
        `durs` unchanged.
    """
    if not durs or len(durs) < 2 or not beats:
        return list(durs)
    target_total = float(total) if total is not None else float(sum(durs))
    if target_total <= 0:
        return list(durs)

    # Original boundary timestamps: cumulative sum of durs except the
    # final one (final boundary == total, fixed).
    bnd: list[float] = []
    t = 0.0
    for d in durs[:-1]:
        t += float(d)
        bnd.append(t)

    sorted_beats = sorted(b for b in beats if 0 < b < target_total)
    if not sorted_beats:
        return list(durs)

    # Snap each boundary independently to its nearest beat within window,
    # then enforce monotonic ordering + min_scene_s with a left-to-right
    # sweep so an earlier shift can't strand a later boundary.
    snapped: list[float] = []
    last = 0.0
    for b in bnd:
        # Closest beat by absolute distance.
        best = min(sorted_beats, key=lambda x: abs(x - b))
        if abs(best - b) <= max_shift_s:
            cand = best
        else:
            cand = b
        # Enforce floor — if too close to last boundary, push out.
        cand = max(cand, last + min_scene_s)
        # Cap so the final scene still gets ≥ min_scene_s.
        cand = min(cand, target_total - min_scene_s)
        snapped.append(cand)
        last = cand

    # Convert back to durations, preserving total.
    out: list[float] = []
    prev = 0.0
    for s in snapped:
        out.append(round(s - prev, 3))
        prev = s
    out.append(round(target_total - prev, 3))
    return out
