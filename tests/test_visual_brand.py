"""Tests for DH — visual brand lock."""
import yaml
from pathlib import Path

import pytest

import core.visual_brand as vb


@pytest.fixture
def brand_yaml(tmp_path, monkeypatch):
    """Redirect CONFIG_PATH to a tmp file and reset cache between tests."""
    p = tmp_path / "visual_brand.yaml"
    monkeypatch.setattr(vb, "CONFIG_PATH", p)
    monkeypatch.setattr(vb, "_cache", None)
    yield p
    # Reset cache so other tests don't leak state.
    monkeypatch.setattr(vb, "_cache", None)


def _write(p: Path, **kw):
    with open(p, "w", encoding="utf-8") as f:
        yaml.safe_dump(kw, f)


def test_defaults_when_file_missing(brand_yaml):
    # File doesn't exist -> defaults.
    assert vb.accent_color() == (255, 232, 0, 255)
    assert vb.stroke_color() == (0, 0, 0, 255)
    assert vb.default_music_genre() is None
    assert vb.locked_visual_hook() is None
    assert vb.locked_ken_burns() is None


def test_loads_custom_accent(brand_yaml):
    _write(brand_yaml, accent_color=[200, 50, 100, 255])
    vb.reload()
    assert vb.accent_color() == (200, 50, 100, 255)


def test_locked_ken_burns(brand_yaml):
    _write(brand_yaml, locked_ken_burns="zoom_in")
    vb.reload()
    assert vb.locked_ken_burns() == "zoom_in"
    assert vb.is_brand_locked("ken_burns")


def test_locked_visual_hook(brand_yaml):
    _write(brand_yaml, locked_visual_hook="impact")
    vb.reload()
    assert vb.locked_visual_hook() == "impact"
    assert vb.is_brand_locked("visual_hook")


def test_invalid_color_falls_back_to_default(brand_yaml):
    _write(brand_yaml, accent_color="not-a-color")
    vb.reload()
    assert vb.accent_color() == (255, 232, 0, 255)


def test_three_component_color_appends_alpha(brand_yaml):
    _write(brand_yaml, accent_color=[10, 20, 30])
    vb.reload()
    assert vb.accent_color() == (10, 20, 30, 255)


def test_empty_string_genre_treated_as_none(brand_yaml):
    _write(brand_yaml, default_music_genre="   ")
    vb.reload()
    assert vb.default_music_genre() is None


def test_ken_burns_lock_overrides_bandit(brand_yaml, monkeypatch):
    """When brand-lock is set, pick_motion always returns the locked id."""
    _write(brand_yaml, locked_ken_burns="zoom_out_center")
    vb.reload()
    from core import ken_burns as kb
    # Run many times to be sure bandit randomness can't override the lock.
    assert kb.pick_motion() == "zoom_out_center"
    for _ in range(10):
        assert kb.pick_motion() == "zoom_out_center"
