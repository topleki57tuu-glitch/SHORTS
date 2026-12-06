"""Regression tests for the abstract-phrase anchoring in visual_keywords.

Real failure: video 103 had Pexels return a sneaker store clip for the
keyword 'personalized recommendations' because Pexels matches literal
tag words and "recommendations" exists in lifestyle/sales content.
The fix is an in-process post-filter that rewrites fully-abstract
phrases into safe tech-anchored variants before they hit the search.
"""
from __future__ import annotations

import pytest

from core.visual_keywords import _anchor_if_abstract, _DEFAULT_ANCHOR


def test_fully_abstract_phrase_is_replaced():
    """A phrase made entirely of marketing-speak gets rewritten."""
    out = _anchor_if_abstract("personalized recommendations")
    assert out == _DEFAULT_ANCHOR


def test_phrase_with_concrete_anchor_passes_through():
    """If the phrase already contains 'screen', 'laptop', 'code' etc.
    we must NOT touch it — the LLM did its job."""
    cases = [
        "neural network nodes",
        "data scientist laptop",
        "code on screen abstract",
        "futuristic dashboard interface",
        "ai robot circuit board",
    ]
    for c in cases:
        assert _anchor_if_abstract(c) == c, f"unexpectedly rewrote {c!r}"


def test_partially_abstract_phrase_gets_anchor_appended():
    """Mixed phrase like 'user analysis' — 'analysis' is abstract,
    'user' is abstract, but no concrete tech word. Append 'screen'."""
    out = _anchor_if_abstract("recommendation engine")
    # 'engine' isn't in abstract set, isn't an anchor → "engine" stays;
    # we still append " screen" to be safe.
    assert "screen" in out


def test_empty_phrase_returns_default():
    assert _anchor_if_abstract("") == _DEFAULT_ANCHOR


def test_real_video_103_failure_mode():
    """The exact phrase that produced the sneaker-store bug must be filtered."""
    out = _anchor_if_abstract("personalized recommendations")
    # The output must NOT contain any of the abstract trigger words alone;
    # it should be the safe default which is rich in concrete tokens.
    assert "code" in out or "screen" in out or "technology" in out
    assert "personalized" not in out


def test_punctuation_and_dashes_handled():
    """Hyphens, casing, extra spaces shouldn't break the detector."""
    out = _anchor_if_abstract("Personalized-Recommendations")
    assert out == _DEFAULT_ANCHOR
    out = _anchor_if_abstract("  user   experience  ")
    assert out == _DEFAULT_ANCHOR


def test_alphanumeric_phrase_with_anchor_kept():
    """A phrase like 'k8s cluster dashboard' has digits — must still pass."""
    assert _anchor_if_abstract("k8s cluster dashboard") == "k8s cluster dashboard"
