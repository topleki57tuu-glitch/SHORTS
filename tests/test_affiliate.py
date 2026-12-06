"""Smoke tests for core.affiliate."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import affiliate  # noqa: E402


def test_add_utm_appends_required_params():
    url = "https://example.com/product?ref=abc"
    out = affiliate._add_utm(url, video_id=42)
    assert "utm_source=youtube" in out
    assert "utm_medium=shorts" in out
    assert "utm_campaign=v42" in out
    assert "ref=abc" in out  # original kept


def test_add_utm_handles_no_query_string():
    url = "https://example.com/product"
    out = affiliate._add_utm(url, video_id=1)
    assert out.startswith("https://example.com/product?")
    assert "utm_source=youtube" in out


def test_add_utm_with_no_video_id():
    url = "https://example.com/x"
    out = affiliate._add_utm(url, video_id=None)
    assert "utm_source=youtube" in out
    assert "utm_campaign" not in out


def test_add_utm_invalid_url_returns_input():
    """Garbage URL: function should not raise."""
    bad = "not a url at all"
    out = affiliate._add_utm(bad, video_id=1)
    # urlparse won't raise on garbage; we just ensure no exception
    assert isinstance(out, str)


def test_pick_for_returns_list():
    """Even with empty/missing config, must return a list (may be empty)."""
    out = affiliate.pick_for("test topic", "test script", limit=2)
    assert isinstance(out, list)
    assert len(out) <= 2


def test_list_setup_returns_list():
    out = affiliate.list_setup()
    assert isinstance(out, list)
    for item in out:
        assert "id" in item
        assert "configured" in item
