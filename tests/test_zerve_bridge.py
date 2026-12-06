"""Tests for core.zerve_bridge — optional cross-channel fact cache.

The bridge is **strictly soft-fail**: any network error, non-2xx
response, malformed JSON, or empty URL must NOT raise and must NOT
break the local research pipeline. These tests pin that contract.
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest

from core import zerve_bridge as zb


# ---------------- helpers ----------------

class _Resp:
    def __init__(self, status_code: int, payload: dict | None = None,
                 content: bytes = b""):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content or (b"{}" if payload else b"")

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _reset_settings(monkeypatch):
    """Each test sets its own ZERVE_BRIDGE_URL; default to disabled."""
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "", raising=False)
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_TOKEN", "", raising=False)
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_TIMEOUT_S", 0.5, raising=False)
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_MIN_FACTS", 3, raising=False)
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_MAX_AGE_S", 604800, raising=False)
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_CHANNEL_ID", "test-chan",
                        raising=False)
    yield


# ---------------- is_enabled ----------------

def test_is_enabled_false_when_url_empty():
    assert zb.is_enabled() is False


def test_is_enabled_true_when_url_set(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://localhost:8000")
    assert zb.is_enabled() is True


# ---------------- lookup ----------------

def test_lookup_returns_none_when_disabled():
    assert zb.lookup("Rust") is None


def test_lookup_returns_none_on_404(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.get",
               return_value=_Resp(404, {"detail": "miss"})):
        assert zb.lookup("Rust") is None


def test_lookup_returns_none_on_network_error(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.get",
               side_effect=ConnectionError("DNS dead")):
        assert zb.lookup("Rust") is None


def test_lookup_returns_none_on_thin_cache(monkeypatch):
    """min_facts default is 3 — a 2-fact hit should miss."""
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.get", return_value=_Resp(
        200,
        {"facts": ["one", "two"], "sources": [], "age_s": 100},
    )):
        assert zb.lookup("Rust") is None


def test_lookup_returns_facts_on_hit(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    payload = {
        "facts": ["Rust 2010", "memory safety", "Mozilla origin"],
        "sources": [{"title": "Wiki", "url": "https://en.wikipedia.org/x"}],
        "age_s": 3600,
        "channels": ["sister-channel"],
    }
    with patch("core.zerve_bridge.requests.get",
               return_value=_Resp(200, payload)) as gm:
        out = zb.lookup("Rust language")
    assert out is not None
    assert out["facts"] == payload["facts"]
    assert out["sources"] == payload["sources"]
    assert out["age_s"] == 3600
    # Verify request shape: topic + min_facts + max_age_s in params.
    _, kwargs = gm.call_args
    assert kwargs["params"]["topic"] == "Rust language"
    assert kwargs["params"]["min_facts"] == 3
    assert kwargs["params"]["max_age_s"] == 604800


def test_lookup_sends_bearer_token_when_configured(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_TOKEN", "secret-abc")
    with patch("core.zerve_bridge.requests.get",
               return_value=_Resp(404, {"detail": "miss"})) as gm:
        zb.lookup("Rust")
    _, kwargs = gm.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer secret-abc"


# ---------------- ingest ----------------

def test_ingest_noop_when_disabled():
    assert zb.ingest("Rust", ["fact-a"]) is False


def test_ingest_noop_when_empty(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    # No topic.
    assert zb.ingest("", ["fact"]) is False
    # No facts.
    assert zb.ingest("Rust", []) is False


def test_ingest_returns_true_on_success(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.post", return_value=_Resp(
        200,
        {"ok": True, "facts_total": 5, "channels_total": 1},
    )) as pm:
        ok = zb.ingest(
            "Rust", ["a", "b", "c"],
            sources=[{"title": "Wiki", "url": "https://w.example/r"}],
        )
    assert ok is True
    # Validate body shape.
    _, kwargs = pm.call_args
    body = kwargs["json"]
    assert body["topic"] == "Rust"
    assert body["facts"] == ["a", "b", "c"]
    assert body["sources"][0]["url"] == "https://w.example/r"
    assert body["channel_id"] == "test-chan"


def test_ingest_soft_fails_on_5xx(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.post",
               return_value=_Resp(503, {"err": "down"})):
        assert zb.ingest("Rust", ["a", "b", "c"]) is False


def test_ingest_soft_fails_on_exception(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    with patch("core.zerve_bridge.requests.post",
               side_effect=TimeoutError("slow")):
        assert zb.ingest("Rust", ["a", "b", "c"]) is False


def test_ingest_omits_channel_id_when_empty(monkeypatch):
    """Empty channel_id must be sent as null, not as empty string,
    so the bridge can treat it as 'anonymous contributor'."""
    from config import settings
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_URL", "http://x")
    monkeypatch.setattr(settings, "ZERVE_BRIDGE_CHANNEL_ID", "")
    with patch("core.zerve_bridge.requests.post",
               return_value=_Resp(200, {"ok": True})) as pm:
        zb.ingest("Rust", ["a", "b", "c"])
    body = pm.call_args.kwargs["json"]
    assert body["channel_id"] is None
