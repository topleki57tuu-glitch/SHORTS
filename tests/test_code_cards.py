"""
Tests for the Carbon-style code-card pipeline:

  - render_code_card produces a non-trivial RGBA image with the right
    palette (sanity that pygments + PIL composed correctly).
  - propose_code_cards filters out cards whose anchor isn't in the
    script (LLM hallucinations).
  - propose_code_cards clamps oversized snippets to MAX_LINES_PER_CARD.
  - sidecar round-trip works.
  - resolve_anchor_to_time finds the right slot in word timings, even
    with morphological suffix variation.
  - build_overlays returns an empty list when no sidecar / no anchor
    matches, and a non-empty list when both line up.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch, AsyncMock

import pytest


# ---- renderer ----

def test_render_code_card_produces_rgba_image_with_dimensions():
    from core.code_render import render_code_card, WIDTH

    img = render_code_card("def foo():\n    return 42", lang="python")
    assert img.mode == "RGBA"
    # Width includes the shadow padding on both sides.
    assert img.size[0] >= WIDTH
    assert img.size[1] > 100


def test_render_code_card_handles_unknown_language():
    from core.code_render import render_code_card

    img = render_code_card("ничего особенного", lang="brainfuck-but-not-quite")
    assert img.mode == "RGBA"
    # Falls through to plain monochrome render — still produces output.
    assert img.size[1] > 50


def test_render_empty_code_returns_tiny_transparent():
    from core.code_render import render_code_card

    img = render_code_card("", lang="python")
    assert img.size == (1, 1)


# ---- card validation / propose ----

def test_truncate_card_clamps_long_snippets():
    from core.code_cards import _truncate_card, MAX_LINES_PER_CARD

    long_code = "\n".join(f"line_{i} = {i}" for i in range(20))
    card = _truncate_card({"lang": "python", "code": long_code, "anchor": "пример"})
    assert card is not None
    assert card["code"].count("\n") <= MAX_LINES_PER_CARD - 1


def test_truncate_card_rejects_garbage():
    from core.code_cards import _truncate_card

    assert _truncate_card({}) is None
    assert _truncate_card({"lang": "python", "code": "x", "anchor": ""}) is None
    assert _truncate_card({"lang": "", "code": "x", "anchor": "abc"}) is None
    # Anchor too short.
    assert _truncate_card({"lang": "py", "code": "x", "anchor": "no"}) is None


@pytest.mark.asyncio
async def test_propose_drops_cards_with_anchor_not_in_script(monkeypatch):
    from core import code_cards

    monkeypatch.setattr("config.settings.CODE_CARDS_ENABLED", True)
    fake_llm_response = json.dumps([
        {"lang": "python", "code": "for i in items: pass", "anchor": "пишут i = 0"},
        {"lang": "python", "code": "ok = True", "anchor": "totally-not-in-script"},
    ])
    mock_gen = AsyncMock(return_value=fake_llm_response)
    monkeypatch.setattr(code_cards.llm_service, "generate", mock_gen)

    cards = await code_cards.propose_code_cards(
        topic="enumerate", script="Многие пишут i = 0 перед циклом."
    )
    assert len(cards) == 1
    assert cards[0]["anchor"] == "пишут i = 0"


@pytest.mark.asyncio
async def test_propose_returns_empty_when_disabled(monkeypatch):
    from core import code_cards

    monkeypatch.setattr("config.settings.CODE_CARDS_ENABLED", False)
    mock_gen = AsyncMock(return_value="[]")
    monkeypatch.setattr(code_cards.llm_service, "generate", mock_gen)

    cards = await code_cards.propose_code_cards(topic="t", script="s text")
    assert cards == []
    mock_gen.assert_not_called()


# ---- sidecar round-trip ----

def test_sidecar_roundtrip(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config.settings, "PROJECT_ROOT", tmp_path)
    from core import code_cards

    cards_in = [{"lang": "python", "code": "x = 1", "anchor": "запиши x"}]
    p = code_cards.write_sidecar(42, cards_in)
    assert p is not None and p.exists()

    cards_out = code_cards.load_sidecar(42)
    assert cards_out == cards_in


def test_load_sidecar_returns_empty_when_missing(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config.settings, "PROJECT_ROOT", tmp_path)
    from core import code_cards

    assert code_cards.load_sidecar(999_999) == []


# ---- anchor → time ----

def test_resolve_anchor_finds_exact_match():
    from core.code_cards import resolve_anchor_to_time

    words = [
        {"word": "Многие",   "start": 0.0, "end": 0.4},
        {"word": "пишут",    "start": 0.4, "end": 0.7},
        {"word": "i",        "start": 0.7, "end": 0.8},
        {"word": "=",        "start": 0.8, "end": 0.85},
        {"word": "0",        "start": 0.85, "end": 0.95},
        {"word": "перед",    "start": 1.0, "end": 1.3},
        {"word": "циклом",   "start": 1.3, "end": 1.7},
    ]
    rng = resolve_anchor_to_time("пишут i = 0", words, default_dur_s=4.0)
    assert rng is not None
    start, end = rng
    # End-of-anchor = end of "0" = 0.95; card window starts there.
    assert 0.9 <= start <= 1.0
    assert end == pytest.approx(start + 4.0)


def test_resolve_anchor_handles_morphology():
    """Russian suffix variation: 'циклы' should still match 'цикл'."""
    from core.code_cards import resolve_anchor_to_time

    words = [
        {"word": "Используй", "start": 0.0, "end": 0.5},
        {"word": "циклы",     "start": 0.5, "end": 0.9},
    ]
    rng = resolve_anchor_to_time("используй цикл", words)
    assert rng is not None
    assert rng[0] >= 0.8


def test_resolve_anchor_returns_none_on_no_match():
    from core.code_cards import resolve_anchor_to_time

    words = [{"word": "ничего", "start": 0.0, "end": 0.5}]
    assert resolve_anchor_to_time("совсем другое", words) is None


# ---- composer overlay builder ----

class _FakeImageClip:
    """Minimal stand-in for moviepy.editor.ImageClip used in unit tests."""
    def __init__(self, arr):
        self.arr = arr
        self.start = 0.0
        self.duration = 0.0
        self.position = (0, 0)
    def set_start(self, t):
        self.start = t
        return self
    def set_duration(self, d):
        self.duration = d
        return self
    def set_position(self, pos):
        self.position = pos
        return self
    def crossfadein(self, _d):
        return self
    def crossfadeout(self, _d):
        return self


def test_build_overlays_returns_empty_when_disabled(monkeypatch):
    monkeypatch.setattr("config.settings.CODE_CARDS_ENABLED", False)
    from core.code_card_overlays import build_overlays

    out = build_overlays(
        ImageClip=_FakeImageClip, width=1080, height=1920,
        duration_s=30, video_id=1, words=[],
    )
    assert out == []


def test_build_overlays_returns_empty_with_no_words(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config.settings, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config.settings, "CODE_CARDS_ENABLED", True)
    from core import code_cards
    code_cards.write_sidecar(7, [
        {"lang": "python", "code": "x=1", "anchor": "пишут x"}
    ])

    from core.code_card_overlays import build_overlays
    out = build_overlays(
        ImageClip=_FakeImageClip, width=1080, height=1920,
        duration_s=30, video_id=7, words=None,
    )
    assert out == []


def test_build_overlays_emits_scrim_and_card_when_anchor_resolves(tmp_path, monkeypatch):
    """Each resolved card emits TWO clips: a scrim (z-order: under) and
    the card itself (z-order: over). The scrim must be wider/taller than
    the card so it visually halos beyond the panel edges."""
    import config
    monkeypatch.setattr(config.settings, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config.settings, "CODE_CARDS_ENABLED", True)
    monkeypatch.setattr(config.settings, "CODE_CARDS_DURATION_S", 3.0)

    from core import code_cards
    code_cards.write_sidecar(11, [
        {"lang": "python", "code": "for i, x in enumerate(items):\n    print(i, x)",
         "anchor": "используй enumerate"}
    ])

    words = [
        {"word": "используй", "start": 1.0, "end": 1.5},
        {"word": "enumerate", "start": 1.5, "end": 2.2},
    ]

    from core.code_card_overlays import build_overlays, SCRIM_PADDING
    out = build_overlays(
        ImageClip=_FakeImageClip, width=1080, height=1920,
        duration_s=30, video_id=11, words=words,
    )
    assert len(out) == 2, "scrim + card per resolved anchor"
    scrim_clip, card_clip = out
    # Both clips share start/duration with the card window.
    assert scrim_clip.start == card_clip.start
    assert scrim_clip.duration == card_clip.duration
    assert 2.1 <= card_clip.start <= 2.3
    assert card_clip.duration == pytest.approx(3.0)
    # Card position: centred horizontally, ~30% from top.
    cx, cy = card_clip.position
    assert 0 <= cx < 1080
    assert 400 < cy < 700
    # Scrim is positioned SCRIM_PADDING px above-and-left of the card so
    # the halo extends past every card edge.
    sx, sy = scrim_clip.position
    assert sx == cx - SCRIM_PADDING
    assert sy == cy - SCRIM_PADDING


def test_scrim_is_larger_than_card_image():
    """Sanity that the scrim PIL image really is bigger than the card."""
    from core.code_card_overlays import _build_scrim_image, SCRIM_PADDING

    card_size = (800, 400)
    scrim = _build_scrim_image(card_size)
    sw, sh = scrim.size
    assert sw == card_size[0] + SCRIM_PADDING * 2
    assert sh == card_size[1] + SCRIM_PADDING * 2
    # Centre pixel must be partially-opaque dark (the rounded-rect
    # body, post-blur). Edge pixels must be fully transparent (the
    # blur fades to 0 at the canvas edge).
    centre = scrim.getpixel((sw // 2, sh // 2))
    edge = scrim.getpixel((0, 0))
    assert centre[3] > 100, f"scrim centre should be dark; alpha={centre[3]}"
    # GaussianBlur leaks a tiny amount past the rounded-rect; <10/255
    # is visually indistinguishable from fully transparent.
    assert edge[3] < 10, f"scrim edge should be near-transparent; alpha={edge[3]}"
