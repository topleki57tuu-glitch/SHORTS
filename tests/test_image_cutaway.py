"""Tests for core.image_cutaway — keyword-triggered icon overlays."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image

from core import image_cutaway as ic


# ---------------------------------------------------------------- manifest

@pytest.fixture
def tiny_manifest(tmp_path) -> Path:
    p = tmp_path / "_manifest.yaml"
    p.write_text(
        yaml.safe_dump({
            "triggers": [
                {"icon": "python", "label": "PYTHON", "color": "#3776AB",
                 "aliases": ["python", "питон"]},
                {"icon": "react",  "label": "REACT",  "color": "#61DAFB",
                 "aliases": ["react"]},
                {"icon": "docker", "label": "DOCKER", "color": "#2496ED",
                 "aliases": ["docker", "докер"]},
            ]
        }),
        encoding="utf-8",
    )
    return p


def test_load_manifest_parses_triggers(tiny_manifest):
    triggers = ic.load_manifest(tiny_manifest)
    icons = [t.icon for t in triggers]
    assert icons == ["python", "react", "docker"]
    assert triggers[0].label == "PYTHON"
    # ASCII alias kept as-is, Cyrillic alias kept lowercase.
    assert "python" in triggers[0].aliases
    assert "питон" in triggers[0].aliases


def test_load_manifest_missing_file_returns_empty(tmp_path):
    assert ic.load_manifest(tmp_path / "nope.yaml") == []


# ---------------------------------------------------------------- matching

def test_ascii_alias_requires_exact_match():
    trig = ic.Trigger(icon="react", label="REACT", color="#0", aliases=("react",))
    # word must match exactly — "reaction" must NOT fire.
    assert ic._alias_hits_word("react", "react") is True
    assert ic._alias_hits_word("react", "reaction") is False
    assert ic._alias_hits_word("react", "rear") is False


def test_cyrillic_alias_uses_prefix_match():
    """Russian morphology: 'питон' must hit all case endings."""
    trig = ic.Trigger(icon="python", label="PYTHON", color="#0", aliases=("питон",))
    for inflection in ("питон", "питона", "питоном", "питоновский"):
        assert ic._alias_hits_word("питон", inflection) is True, inflection
    # But unrelated words must NOT match.
    assert ic._alias_hits_word("питон", "пит") is False


# -------------------------------------------------------------- scheduling

def _w(word: str, t: float, dur: float = 0.3) -> dict:
    return {"word": word, "start": t, "end": t + dur}


def test_find_cutaway_moments_picks_known_keywords(tiny_manifest):
    triggers = ic.load_manifest(tiny_manifest)
    words = [
        _w("В", 0.5), _w("Python", 1.0), _w("есть", 1.8),
        _w("Docker", 5.0), _w("и", 5.6), _w("точка", 6.0),
    ]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0, min_gap_s=2.0,
    )
    assert [p[1].icon for p in placements] == ["python", "docker"]
    # Each landed at the spoken word's start.
    assert pytest.approx(placements[0][0], abs=1e-6) == 1.0
    assert pytest.approx(placements[1][0], abs=1e-6) == 5.0


def test_find_cutaway_moments_respects_skip_windows(tiny_manifest):
    """Hook + outro zones must be honoured — a cutaway whose visible
    window overlaps either gets dropped."""
    triggers = ic.load_manifest(tiny_manifest)
    words = [_w("Python", 1.0), _w("React", 18.5)]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0,
        skip_windows=[(0.0, 2.5), (17.0, 20.0)],
        cutaway_dur_s=0.7,
    )
    # Both candidates fall inside skip windows → no cutaways.
    assert placements == []


def test_find_cutaway_moments_one_per_trigger(tiny_manifest):
    """Five 'Python' mentions must yield only ONE cutaway. Otherwise the
    same icon would pop repeatedly — looks like a glitch."""
    triggers = ic.load_manifest(tiny_manifest)
    words = [_w(f"Python", t) for t in (1.0, 4.5, 8.0, 11.5, 15.0)]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0, min_gap_s=1.5,
    )
    assert len(placements) == 1
    assert placements[0][1].icon == "python"


def test_find_cutaway_moments_min_gap_enforced(tiny_manifest):
    triggers = ic.load_manifest(tiny_manifest)
    # Two different triggers close together — gap should suppress the second.
    words = [_w("Python", 1.0), _w("React", 1.5), _w("Docker", 6.0)]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0, min_gap_s=3.0,
    )
    assert [p[1].icon for p in placements] == ["python", "docker"]


def test_find_cutaway_moments_max_cap(tiny_manifest):
    triggers = ic.load_manifest(tiny_manifest)
    words = [
        _w("Python", 1.0), _w("React", 4.5), _w("Docker", 8.0),
    ]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0, min_gap_s=2.0,
        max_per_video=2,
    )
    assert len(placements) == 2


def test_find_cutaway_moments_ignores_substring_in_ascii():
    """Bug guard: 'react' must NOT fire on 'reaction'."""
    triggers = [ic.Trigger(icon="react", label="REACT", color="#0",
                            aliases=("react",))]
    words = [_w("reaction", 1.0), _w("reactor", 2.5)]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0,
    )
    assert placements == []


# ---------------------------------------------------------------- rendering

def test_monogram_letters_picks_sensible_initials():
    assert ic._monogram_letters("python") == "PY"
    assert ic._monogram_letters("openai") == "OP"
    assert ic._monogram_letters("node.js") == "NJ"
    assert ic._monogram_letters("k8s") == "K8"
    assert ic._monogram_letters("js") == "JS"


def test_resolve_icon_falls_back_to_monogram_when_png_absent(tmp_path):
    trig = ic.Trigger(icon="nopngfound", label="NPF", color="#FF0000",
                       aliases=("nopngfound",))
    img = ic.resolve_icon_image(trig, icons_dir=tmp_path, target=120)
    # Image returned, square, non-empty.
    assert isinstance(img, Image.Image)
    assert img.size == (120, 120)


def test_resolve_icon_loads_real_png_when_present(tmp_path):
    trig = ic.Trigger(icon="myicon", label="MY", color="#000000",
                       aliases=("myicon",))
    # Drop a tiny solid PNG into icons_dir.
    fake = Image.new("RGBA", (300, 300), (200, 50, 50, 255))
    fake.save(tmp_path / "myicon.png")
    img = ic.resolve_icon_image(trig, icons_dir=tmp_path, target=120)
    # Got resized down to the target.
    assert max(img.size) == 120
    # Mostly red — confirms it loaded our PNG, not a monogram.
    px = np.array(img)
    assert px[60, 60, 0] > 150


def test_render_cutaway_frame_outputs_correct_shape(tmp_path):
    trig = ic.Trigger(icon="python", label="PYTHON", color="#3776AB",
                       aliases=("python",))
    icon = ic.resolve_icon_image(trig, icons_dir=tmp_path)
    frame = ic.render_cutaway_frame(trig, width=1080, height=1920, icon_img=icon)
    assert frame.shape == (1920, 1080, 4)
    # Card lives on the right edge: left half should be fully transparent.
    assert frame[:, :100, 3].max() == 0
    # Right portion should have non-transparent card pixels.
    assert frame[:, 800:, 3].max() > 200


# ---------------------------------------------------------------- public API

def test_build_overlays_no_words_returns_empty():
    assert ic.build_overlays(
        ImageClip=object, words=None, width=1080, height=1920, duration_s=20.0,
    ) == []


def test_build_overlays_no_manifest_returns_empty(tmp_path):
    # Point manifest at a non-existent file.
    out = ic.build_overlays(
        ImageClip=object, words=[_w("Python", 1.0)],
        width=1080, height=1920, duration_s=20.0,
        manifest_path=tmp_path / "nope.yaml",
        icons_dir=tmp_path,
    )
    assert out == []


def test_build_overlays_returns_clips_when_matches_found(tiny_manifest, tmp_path):
    """End-to-end: matched keyword should produce one clip per match."""
    captured = []

    class FakeImageClip:
        def __init__(self, frame): self.frame = frame
        def set_start(self, t): self.start = t; return self
        def set_duration(self, d): self.duration = d; return self
        def crossfadein(self, d): return self
        def crossfadeout(self, d): return self
        def fx(self, *a, **kw): return self
        def __init_subclass__(cls): captured.append(cls)

    words = [_w("Python", 1.0), _w("Docker", 6.0)]
    clips = ic.build_overlays(
        ImageClip=FakeImageClip, words=words,
        width=1080, height=1920, duration_s=20.0,
        manifest_path=tiny_manifest, icons_dir=tmp_path,
    )
    assert len(clips) == 2
    assert all(hasattr(c, "frame") for c in clips)
    assert all(c.start in (1.0, 6.0) for c in clips)
