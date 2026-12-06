"""Tests for core.nameplate — lower-third name plate overlay."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image

from core import nameplate as nm
from core import image_cutaway as ic


# ----------------------------------------------------------------- fixtures

@pytest.fixture
def tiny_manifest(tmp_path) -> Path:
    p = tmp_path / "_manifest.yaml"
    p.write_text(
        yaml.safe_dump({
            "triggers": [
                {"icon": "python", "label": "PYTHON", "color": "#3776AB",
                 "aliases": ["python"]},
                {"icon": "react", "label": "REACT", "color": "#61DAFB",
                 "aliases": ["react"]},
            ]
        }),
        encoding="utf-8",
    )
    return p


def _w(word: str, t: float, dur: float = 0.3) -> dict:
    return {"word": word, "start": t, "end": t + dur}


# ----------------------------------------------------------------- selection

def test_select_nameplate_picks_first_match(tiny_manifest):
    """First eligible trigger wins — order in script matters."""
    words = [_w("React", 4.0), _w("Python", 7.5)]
    pick = nm.select_nameplate(
        words, duration_s=20.0, manifest_path=tiny_manifest,
    )
    assert pick is not None
    t, trig = pick
    assert trig.icon == "react"
    assert t == 4.0


def test_select_nameplate_returns_none_when_no_match(tiny_manifest):
    words = [_w("привет", 1.0), _w("мир", 2.0)]
    pick = nm.select_nameplate(
        words, duration_s=20.0, manifest_path=tiny_manifest,
    )
    assert pick is None


def test_select_nameplate_respects_skip_windows(tiny_manifest):
    """Plate must not land inside hook/outro slots."""
    words = [_w("Python", 1.0)]   # inside hook
    pick = nm.select_nameplate(
        words, duration_s=20.0, manifest_path=tiny_manifest,
        skip_windows=[(0.0, 2.5)],
    )
    assert pick is None


def test_select_nameplate_none_without_words(tiny_manifest):
    assert nm.select_nameplate(
        None, duration_s=20.0, manifest_path=tiny_manifest,
    ) is None
    assert nm.select_nameplate(
        [], duration_s=20.0, manifest_path=tiny_manifest,
    ) is None


# ---------------------------------------------------------------- rendering

def test_render_nameplate_frame_shape(tmp_path):
    trig = ic.Trigger(icon="python", label="PYTHON", color="#3776AB",
                       aliases=("python",))
    icon = ic.resolve_icon_image(trig, icons_dir=tmp_path)
    frame = nm.render_nameplate_frame(
        trig, width=1080, height=1920, icon_img=icon,
    )
    assert frame.shape == (1920, 1080, 4)
    # The plate lives at ~62-74% of the canvas height. Top/bottom strips
    # outside that band should be transparent.
    assert frame[:int(1920 * 0.55), :, 3].max() == 0
    # And the band itself should have opaque pixels.
    band = frame[int(1920 * 0.62):int(1920 * 0.74), :, 3]
    assert band.max() > 200


def test_render_nameplate_subtitle_line_renders(tmp_path):
    """When ``sub_label`` is provided, additional pixels should appear
    in the lower portion of the bar."""
    trig = ic.Trigger(icon="python", label="PYTHON", color="#3776AB",
                       aliases=("python",))
    icon = ic.resolve_icon_image(trig, icons_dir=tmp_path)
    f1 = nm.render_nameplate_frame(
        trig, width=720, height=1280, icon_img=icon, sub_label=None,
    )
    f2 = nm.render_nameplate_frame(
        trig, width=720, height=1280, icon_img=icon,
        sub_label="programming language",
    )
    assert not np.array_equal(f1, f2)


# ------------------------------------------------------------------ public

class _FakeImageClip:
    def __init__(self, frame): self.frame = frame
    def set_start(self, t): self.start = t; return self
    def set_duration(self, d): self.duration = d; return self
    def crossfadein(self, d): return self
    def crossfadeout(self, d): return self


def test_build_overlays_returns_clip_and_exclude_set(tiny_manifest, tmp_path):
    words = [_w("Python", 4.0)]
    clips, excluded = nm.build_overlays(
        ImageClip=_FakeImageClip,
        words=words, width=1080, height=1920, duration_s=20.0,
        manifest_path=tiny_manifest, icons_dir=tmp_path,
    )
    assert len(clips) == 1
    assert excluded == {"python"}
    assert clips[0].start == 4.0


def test_build_overlays_empty_when_no_match(tiny_manifest, tmp_path):
    words = [_w("привет", 4.0)]
    clips, excluded = nm.build_overlays(
        ImageClip=_FakeImageClip,
        words=words, width=1080, height=1920, duration_s=20.0,
        manifest_path=tiny_manifest, icons_dir=tmp_path,
    )
    assert clips == []
    assert excluded == set()


# ----------------------------------------------- coordination with cutaway

def test_image_cutaway_honours_exclude_icons(tiny_manifest, tmp_path):
    """Once the nameplate reserves an icon, image_cutaway must not fire
    for it — even if the keyword appears multiple times."""
    triggers = ic.load_manifest(tiny_manifest)
    words = [_w("Python", 4.0), _w("React", 7.5)]
    placements = ic.find_cutaway_moments(
        words, triggers, duration_s=20.0,
        exclude_icons={"python"},
    )
    icons = [p[1].icon for p in placements]
    assert "python" not in icons
    # React is still free to fire as a cutaway.
    assert "react" in icons
