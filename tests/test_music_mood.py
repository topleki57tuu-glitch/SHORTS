"""Unit tests for core.music_genres and core.music_mood."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.music_genres import genre_of
from core.music_mood import pick_music


def test_genre_of_synonyms():
    # Test synthwave synonyms
    assert genre_of("retro_neon.mp3") == "synthwave"
    assert genre_of("cyberpunk_drift_05.wav") == "synthwave"
    assert genre_of("workout_trap_beat.mp3") == "synthwave"
    assert genre_of("phonk_signal_pulse.mp3") == "synthwave"

    # Test cinematic synonyms
    assert genre_of("epic_dramatic_trailer.mp3") == "cinematic"
    assert genre_of("suspense_orchestral_dark.wav") == "cinematic"

    # Test corporate synonyms
    assert genre_of("motivational_business.mp3") == "corporate"
    assert genre_of("educational_tutorial_inspiring.mp3") == "corporate"

    # Test lofi synonyms
    assert genre_of("lo-fi_coffee_jazz.mp3") == "lofi"
    assert genre_of("study_lounge_hip_hop.wav") == "lofi"

    # Test ambient synonyms
    assert genre_of("calm_dreamy_sleep.mp3") == "ambient"
    assert genre_of("peaceful_meditation_quiet.wav") == "ambient"

    # Unclassified
    assert genre_of("random_unknown_track.mp3") == ""


def test_pick_music_basic(monkeypatch):
    # Mock weights and history
    monkeypatch.setattr("core.music_perf.weight_for", lambda name: 1.0)
    monkeypatch.setattr("core.music_perf.recent_tracks", lambda n: [])

    files = [
        Path("synthwave_drift.mp3"),
        Path("corporate_tutorial.mp3"),
        Path("lofi_relaxing.mp3"),
    ]

    # curiosity + educational preferred -> synthwave, cinematic, ambient
    chosen = pick_music(files, hook_style="curiosity", format_type="educational")
    assert chosen == Path("synthwave_drift.mp3")


def test_pick_music_rotation_fallback(monkeypatch):
    # Mock weights and history
    # We penalize "synthwave_drift.mp3" by making it very recently played
    # (index < 4 in recent_tracks, giving ×0.03 multiplier)
    monkeypatch.setattr("core.music_perf.weight_for", lambda name: 1.0)
    monkeypatch.setattr("core.music_perf.recent_tracks", lambda n: ["synthwave_drift.mp3"])

    files = [
        Path("synthwave_drift.mp3"),      # penalized
        Path("cinematic_dramatic.mp3"),   # unpenalized, second preference
        Path("lofi_relaxing.mp3"),        # unpenalized, not in preferences
    ]

    # curiosity + educational preferred -> synthwave, cinematic, ambient
    # Synthwave should be skipped because its only track is penalized.
    # It should fall back to cinematic (second preference).
    chosen = pick_music(files, hook_style="curiosity", format_type="educational")
    assert chosen == Path("cinematic_dramatic.mp3")


def test_pick_music_all_preferred_penalized(monkeypatch):
    # Mock weights and history
    # All preferred tracks are penalized (played in last 4 videos)
    monkeypatch.setattr("core.music_perf.weight_for", lambda name: 1.0)
    monkeypatch.setattr(
        "core.music_perf.recent_tracks",
        lambda n: ["synthwave_drift.mp3", "cinematic_dramatic.mp3"]
    )

    files = [
        Path("synthwave_drift.mp3"),      # penalized
        Path("cinematic_dramatic.mp3"),   # penalized
        Path("lofi_relaxing.mp3"),        # unpenalized, but not in preferred
    ]

    # curiosity + educational preferred -> synthwave, cinematic, ambient
    # Since all preferred tracks are penalized, Phase 2 should fall back to preferred genres
    # allowing penalized tracks, instead of choosing the unpenalized non-preferred lofi track.
    # It will choose either synthwave_drift.mp3 or cinematic_dramatic.mp3.
    chosen = pick_music(files, hook_style="curiosity", format_type="educational")
    assert chosen in (Path("synthwave_drift.mp3"), Path("cinematic_dramatic.mp3"))


def test_pick_music_brand_lock(monkeypatch):
    # Test visual brand lock overrides hook mapping but still rotates
    monkeypatch.setattr("core.visual_brand.default_music_genre", lambda: "lofi")
    monkeypatch.setattr("core.music_perf.weight_for", lambda name: 1.0)
    monkeypatch.setattr("core.music_perf.recent_tracks", lambda n: ["lofi_relaxing.mp3"])

    files = [
        Path("synthwave_drift.mp3"),      # preferred by curiosity but should be ignored due to brand lock
        Path("lofi_relaxing.mp3"),        # brand-locked but penalized
        Path("lofi_study.mp3"),           # brand-locked and unpenalized
    ]

    # curiosity + educational normally prefers synthwave.
    # Brand lock to "lofi" should override it.
    # Inside "lofi", it should choose the unpenalized "lofi_study.mp3".
    chosen = pick_music(files, hook_style="curiosity", format_type="educational")
    assert chosen == Path("lofi_study.mp3")
