"""
Mood-aware background music selection.

Maps (hook_style, format_type) to a preferred set of music genre prefixes
already present in `assets/music/`. Falls back to any track if none of the
preferred genres match.

Genres (detected from filename prefix, case-insensitive):
  - ambient        -> calm/educational
  - cinematic      -> dramatic/shocking
  - corporate      -> professional/tutorial
  - lofi           -> chill/relatable
  - synthwave      -> energetic/tech/curiosity
"""
from __future__ import annotations

import random
import re
from pathlib import Path

from core.logger import logger


# (hook_style, format_type) -> ordered list of preferred genre keywords.
# First-match-wins; the list is searched in order.
MOOD_MAP: dict[tuple[str, str], list[str]] = {
    # SHOCKING hooks — drive energy with cinematic builds or synthwave.
    ("shocking", "educational"):   ["cinematic", "synthwave"],
    ("shocking", "tutorial"):      ["cinematic", "synthwave"],
    ("shocking", "entertainment"): ["cinematic", "synthwave"],
    # CURIOSITY hooks — synthwave / cinematic give "mystery" vibe.
    ("curiosity", "educational"):   ["synthwave", "cinematic", "ambient"],
    ("curiosity", "tutorial"):      ["synthwave", "ambient"],
    ("curiosity", "entertainment"): ["synthwave", "cinematic"],
    # QUESTION hooks — calmer, thoughtful corporate/ambient.
    ("question", "educational"):   ["corporate", "ambient"],
    ("question", "tutorial"):      ["corporate", "lofi"],
    ("question", "entertainment"): ["synthwave", "corporate"],
    # RELATABLE — chill, lofi, friendly corporate.
    ("relatable", "educational"):   ["lofi", "corporate"],
    ("relatable", "tutorial"):      ["lofi", "corporate"],
    ("relatable", "entertainment"): ["lofi", "synthwave"],
}

# Format-only fallback when hook_style is unknown.
FORMAT_FALLBACK: dict[str, list[str]] = {
    "educational": ["corporate", "ambient", "synthwave"],
    "tutorial":    ["lofi", "corporate"],
    "entertainment": ["synthwave", "cinematic"],
}


from core.music_genres import genre_of as _genre_of


def pick_music(
    music_files: list[Path],
    hook_style: str = "",
    format_type: str = "",
) -> Path | None:
    """Pick a track whose genre matches the (hook_style, format_type) mood.

    Falls back to a random track if no genre keywords were present in filenames
    or no preferred genre is available.
    """
    if not music_files:
        return None

    hook = (hook_style or "").strip().lower()
    fmt = (format_type or "").strip().lower()

    by_genre: dict[str, list[Path]] = {}
    for p in music_files:
        g = _genre_of(p)
        by_genre.setdefault(g, []).append(p)

    # Per-track retention weights (high-performing tracks get picked more
    # often). `weight_for` returns NEW_TRACK_WEIGHT for unseen files so we
    # still rotate in fresh music.
    try:
        from core.music_perf import weight_for
    except Exception:
        weight_for = lambda _name: 0.65  # type: ignore[misc,assignment]

    # Recency penalty — multiplier per track based on how many videos
    # back it last appeared. Without this, a single track that scored
    # high on retention would dominate the weighted-random forever
    # (we observed one track at 21/30 videos in production). The penalty
    # decays over recent history so the bandit signal still wins
    # long-term but never produces the same track three videos in a row.
    #
    # Window of N=12: ×0.03 in the last 4 videos (effectively banned),
    # ×0.20 in 5..8 back, ×0.55 in 9..12 back, ×1.0 beyond. Numbers
    # tuned so a 1.0-weighted hot track competes with a fresh-but-
    # never-tried track at 0.65 only after ~9 picks of cooldown.
    try:
        from core.music_perf import recent_tracks
        _recent = recent_tracks(n=12)
    except Exception:
        _recent = []
    
    _recency_idx = {}
    for i, name in enumerate(_recent):
        _recency_idx.setdefault(name, i)

    def _recency_mult(name: str) -> float:
        i = _recency_idx.get(name)
        if i is None:
            return 1.0
        if i < 4:
            return 0.03
        if i < 8:
            return 0.20
        return 0.55

    # Trending-audio boost — multiplies each candidate's weight by the
    # currently-trending genre overlap. Silent fall-through if disabled or
    # the cache is empty.
    try:
        from core.trending_audio import boost_for_filename as _trend_boost
    except Exception:
        _trend_boost = lambda _name: 1.0  # type: ignore[misc,assignment]

    # CD — owner-curated trending-sound boost (×1.3 for files flagged in
    # data/trending_sounds.yaml). Stacks multiplicatively with the genre
    # boost above so a track can compound both signals.
    try:
        from core.trending_sounds import boost_for as _cd_boost
    except Exception:
        _cd_boost = lambda _name: 1.0  # type: ignore[misc,assignment]

    def _weighted_pick(candidates: list[Path]) -> Path:
        """Random pick biased by retention weight * trending boosts * recency penalty.

        Floor of 0.001 (NOT 0.05) so a recently-used hot track is
        effectively excluded from the draw when fresh alternatives
        exist. Without that, ×0.03 recency × 1.0 retention = 0.03 still
        beats a never-tried track at 0.05 floor and the lock-in
        survives.
        """
        weights = [
            max(
                0.001,
                weight_for(p.name)
                * _trend_boost(p.name)
                * _cd_boost(p.name)
                * _recency_mult(p.name),
            )
            for p in candidates
        ]
        return random.choices(candidates, weights=weights, k=1)[0]

    # DH — visual brand lock: a non-null default genre takes priority over
    # the hook/format mapping. Bandit weights still apply within that genre.
    locked_genre = None
    try:
        from core.visual_brand import default_music_genre as _dmg
        locked_genre = _dmg()
    except Exception:
        locked_genre = None

    if locked_genre and by_genre.get(locked_genre):
        tracks = by_genre[locked_genre]
        unpenalized = [p for p in tracks if _recency_mult(p.name) >= 0.20]
        candidates = unpenalized if unpenalized else tracks
        chosen = _weighted_pick(candidates)
        logger.info(
            f"Music mood: brand-locked genre='{locked_genre}' "
            f"track='{chosen.name}' (w={weight_for(chosen.name):.2f}, penalized_allowed={not unpenalized})"
        )
        return chosen

    preferred: list[str] = MOOD_MAP.get((hook, fmt)) or FORMAT_FALLBACK.get(fmt) or []

    # Phase 1: Try preferred genres, only considering tracks that are NOT recently played.
    for g in preferred:
        tracks = by_genre.get(g)
        if tracks:
            unpenalized = [p for p in tracks if _recency_mult(p.name) >= 1.0]
            if unpenalized:
                chosen = _weighted_pick(unpenalized)
                logger.info(
                    f"Music mood: hook='{hook}' fmt='{fmt}' -> genre='{g}' (unpenalized) "
                    f"track='{chosen.name}' (w={weight_for(chosen.name):.2f})"
                )
                return chosen

    # Phase 2: Fallback to preferred genres, allowing recently played (penalized) tracks.
    for g in preferred:
        tracks = by_genre.get(g)
        if tracks:
            chosen = _weighted_pick(tracks)
            logger.info(
                f"Music mood: hook='{hook}' fmt='{fmt}' -> genre='{g}' (fallback, penalized allowed) "
                f"track='{chosen.name}' (w={weight_for(chosen.name):.2f})"
            )
            return chosen

    # No mood match. Pick at random across ALL files (still weighted).
    chosen = _weighted_pick(music_files)
    logger.info(
        f"Music mood: hook='{hook}' fmt='{fmt}' -> no genre match, "
        f"random '{chosen.name}' (w={weight_for(chosen.name):.2f})"
    )
    return chosen

