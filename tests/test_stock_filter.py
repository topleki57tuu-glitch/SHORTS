"""
Tests for ``stock_filter.is_semantic_mismatch`` — the cheap A-lite
substitute for CLIP relevance scoring.

The function exists because Pexels & Pixabay are keyword-tag indexes:
search ``Python programming`` and you can get back a video tagged
``[python, reptile, snake]`` — the wrong meaning of the word. This
filter catches the common dev-homonym collisions (Python/snake,
Java/coffee, Ruby/gem, Rust/metal, ...) without any ML dependency.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _fresh_cache():
    from core.stock_filter import reset_cache
    reset_cache()


# ---- positive (mismatches that MUST be caught) ----

def test_python_query_rejects_snake_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("Python programming code", ["python", "snake", "wildlife"])


def test_java_query_rejects_coffee_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("Java tutorial for beginners", "java, coffee, cup, latte")


def test_ruby_query_rejects_gem_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("Ruby on Rails", ["ruby", "gem", "jewellery"])


def test_rust_query_rejects_corrosion_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("Rust programming language", "rust, metal, iron, corrosion")


def test_swift_query_rejects_bird_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("Swift iOS app", ["swift", "bird", "wildlife"])


# ---- negative (must NOT be over-eager) ----

def test_python_query_accepts_legitimate_dev_tags():
    """Plain 'python + code + computer' is exactly what we want."""
    from core.stock_filter import is_semantic_mismatch

    assert not is_semantic_mismatch(
        "Python programming code",
        ["python", "code", "computer", "developer", "screen"],
    )


def test_no_rule_means_no_mismatch():
    """When the query has zero ruled words, every tag set is accepted."""
    from core.stock_filter import is_semantic_mismatch

    assert not is_semantic_mismatch(
        "developer working on laptop",
        ["developer", "computer", "office", "cat"],  # cat is fine, no rule against
    )


def test_empty_or_none_tags_pass_through():
    from core.stock_filter import is_semantic_mismatch

    assert not is_semantic_mismatch("Python coding", None)
    assert not is_semantic_mismatch("Python coding", "")
    assert not is_semantic_mismatch("Python coding", [])


def test_empty_query_passes():
    from core.stock_filter import is_semantic_mismatch

    assert not is_semantic_mismatch("", ["python", "snake"])


def test_case_insensitive_query_and_tags():
    from core.stock_filter import is_semantic_mismatch

    assert is_semantic_mismatch("PYTHON PROGRAMMING", ["Python", "SNAKE", "Wildlife"])


def test_min_forbidden_hits_threshold():
    """``min_forbidden_hits=2`` requires two forbidden words to appear —
    used by callers who want a stricter accept rate."""
    from core.stock_filter import is_semantic_mismatch

    # Only one forbidden word → at threshold=2 it's NOT a mismatch.
    assert not is_semantic_mismatch(
        "Python code", ["python", "snake"], min_forbidden_hits=2
    )
    assert is_semantic_mismatch(
        "Python code", ["python", "snake", "reptile"], min_forbidden_hits=2
    )


def test_user_yaml_overlay_extends_defaults(tmp_path, monkeypatch):
    """Adding a rule via YAML should override / merge with defaults."""
    from core import stock_filter

    cfg = tmp_path / "stock_filter.yaml"
    cfg.write_text(
        "rules:\n"
        "  haskell:\n"
        "    - moustache\n"
        "    - hipster\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(stock_filter, "CONFIG_PATH", cfg)
    stock_filter.reset_cache()

    assert stock_filter.is_semantic_mismatch("Haskell tutorial", ["haskell", "moustache"])
    # And the bundled rules still work.
    assert stock_filter.is_semantic_mismatch("Python code", ["python", "snake"])
